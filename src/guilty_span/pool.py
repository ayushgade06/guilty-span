"""Runs agent jobs one at a time on the GPU, one process (and so one trace) per run.

Starting Python and flushing spans takes longer than some runs. Each worker therefore loads
early, waits for its turn, and gives the turn up before it flushes. Only the agent run itself
is exclusive, so recorded durations never include queueing.
"""

import json
import os
import subprocess
import sys
from collections import deque
from collections.abc import Iterable, Iterator

GATE = "GUILTY_SPAN_GATE"


def wait_for_turn() -> None:
    if os.environ.get(GATE):
        sys.stdin.readline()


def report(result: dict) -> None:
    print("@@" + json.dumps(result), flush=True)


def run_jobs(jobs: Iterable[list[str]], ready: int = 2) -> Iterator[tuple[list[str], dict]]:
    """Yields (arguments, result) in order. A worker that dies yields an `error` outcome."""
    queue, warm, leaving = deque(jobs), deque(), []

    def start():
        while queue and len(warm) < ready:
            job = queue.popleft()
            process = subprocess.Popen(
                [sys.executable, "-m", "guilty_span.cli", *job],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env={**os.environ, GATE: "1", "PYTHONIOENCODING": "utf-8"},
            )
            warm.append((job, process))

    try:
        start()
        while warm:
            job, process = warm.popleft()
            start()
            process.stdin.write("go\n")
            process.stdin.flush()
            result = {"outcome": "error", "error": "the worker ended without a result"}
            for line in process.stdout:
                if line.startswith("@@"):
                    result = json.loads(line[2:])
                    break
            leaving.append(process)
            yield job, result
    finally:
        for process in leaving:  # let the last spans reach Sentry
            process.communicate(timeout=60)
        for _, process in warm:
            process.kill()
