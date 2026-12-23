"""Reads a trace back out of Sentry and turns it into a publishable case file."""

import getpass
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

KINDS = {
    "gen_ai.invoke_agent": "agent",
    "gen_ai.chat": "model",
    "gen_ai.execute_tool": "tool",
    "http.client": "http",
}
TEXTS = {
    "agent": ("gen_ai.input.messages", "gen_ai.output.messages"),
    "model": ("gen_ai.input.messages", "gen_ai.output.messages"),
    "tool": ("gen_ai.tool.call.arguments", "gen_ai.tool.call.result"),
}
# The only attributes ever requested. Everything else Sentry stores about a span stays in Sentry.
FIELDS = [
    *("id", "parent_span", "span.op", "span.name", "span.status", "span.duration", "precise.start_ts"),
    *("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"),
    *sorted({name for names in TEXTS.values() for name in names}),
]


class ExportError(Exception):
    pass


def get(path: str, **params) -> dict:
    """GET through the Sentry CLI, which holds the login, so no token lives in this repository."""
    command = [shutil.which("sentry") or "sentry", "api", path, "--json"]
    for key, value in params.items():
        for item in value if isinstance(value, list) else [value]:
            command += ["-f", f"{key}={item}"]
    # The CLI caches replies. Without this, polling for new spans repeats the first, empty answer.
    env = {**os.environ, "SENTRY_NO_CACHE": "1"}
    done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    try:
        reply = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise ExportError(f"sentry api {path} failed: {(done.stderr or done.stdout)[:300]}") from None
    if done.returncode or reply.get("status", 200) >= 400:
        raise ExportError(f"sentry api {path} returned {reply.get('status')}: {str(reply.get('body'))[:300]}")
    return reply["body"]


def fetch_trace(trace_id: str, expected_spans: int = 1, wait: float = 120) -> list[dict]:
    """Every span of a trace. Ingestion lags, so ask until all the expected spans have arrived."""
    deadline = time.monotonic() + wait
    org, project = (os.environ.get(name) or "guilty-span" for name in ("SENTRY_ORG", "SENTRY_PROJECT"))
    while True:
        rows = get(
            f"organizations/{org}/events/",
            dataset="spans",
            statsPeriod="30d",
            per_page="100",
            query=f"trace:{trace_id} project:{project}",
            sort="precise.start_ts",
            field=FIELDS,
        )["data"]
        if len(rows) >= expected_spans:
            break
        if time.monotonic() > deadline:
            raise ExportError(f"trace {trace_id}: {len(rows)} spans after {wait:.0f}s, expected {expected_spans}")
        time.sleep(5)
    if len(rows) > expected_spans > 1:
        raise ExportError(f"trace {trace_id}: {len(rows)} spans, expected {expected_spans}")
    return rows


def _tidy(value) -> str:
    """SDK attributes hold JSON text with noise such as "refusal": "None"; drop only those."""
    if value in (None, ""):
        return ""
    try:
        data = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return str(value)

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if v not in ("None", None, [])}
        return [strip(v) for v in node] if isinstance(node, list) else node

    return json.dumps(strip(data), ensure_ascii=False)


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except json.JSONDecodeError:
        return False


def to_spans(rows: list[dict]) -> list[dict]:
    unknown = {r["span.op"] for r in rows} - set(KINDS)
    if unknown:
        raise ExportError(f"unexpected span types: {unknown}")
    start = min(r["precise.start_ts"] for r in rows)
    spans = []
    for row in sorted(rows, key=lambda r: r["precise.start_ts"]):
        kind = KINDS[row["span.op"]]
        texts = [_tidy(row.get(name)) for name in TEXTS.get(kind, ())] or [row["span.name"], ""]
        if kind == "model" and not all(t.startswith(("[", "{")) and _is_json(t) for t in texts):
            raise ExportError(f"span {row['id']}: its messages are cut off or missing")
        tokens = [row.get(f"gen_ai.usage.{side}_tokens") if kind == "model" else None for side in ("input", "output")]
        spans.append(
            {
                "id": row["id"],
                "parent_id": row["parent_span"],
                "kind": kind,
                "name": row["span.name"],
                "start_ms": round((row["precise.start_ts"] - start) * 1000),
                "duration_ms": round(row["span.duration"], 2),
                "status": row["span.status"] or "ok",
                "input": texts[0],
                "output": texts[1],
                "input_tokens": int(tokens[0]) if tokens[0] is not None else None,
                "output_tokens": int(tokens[1]) if tokens[1] is not None else None,
            }
        )
    return spans


LEAKS = {
    "email address": r"[\w.+-]+@[\w-]+\.[\w.]+",
    "Sentry DSN": r"https?://[0-9a-f]{16,}@",
    "token": r"\b(?:sk-|gsk_|sntry[su]_|gh[opsu]_|Bearer\s)[\w-]{6,}",
    "Windows path": r"(?<![A-Za-z])[A-Za-z]:\\\\?[\w ]",
    "home path": r"/(?:Users|home)/\w",
}


def check_leaks(text: str, user: str | None = None) -> None:
    patterns = dict(LEAKS)
    user = user if user is not None else getpass.getuser()
    if len(user) > 2:
        patterns["user name"] = re.escape(user)
    for name, pattern in patterns.items():
        if found := re.search(pattern, text, re.I):
            # Say where, not what: the value itself should not end up in a log.
            raise ExportError(f"{name} found at character {found.start()}; nothing was written")


def validate_case(case: dict) -> None:
    ids = [s["id"] for s in case["spans"]]
    problems = []
    if len(ids) != len(set(ids)):
        problems.append("duplicate span ids")
    if [s for s in case["spans"] if s["parent_id"] is None and s["kind"] != "agent"]:
        problems.append("a root span that is not the agent")
    if sum(s["parent_id"] is None for s in case["spans"]) != 1:
        problems.append("needs exactly one root")
    # A model call that was never recorded leaves its request behind, and because it never closed,
    # later spans name it as their parent too. That is Case 5's evidence. Any other gap is a fault.
    lost = {s["parent_id"] for s in case["spans"] if s["kind"] == "http"} - set(ids)
    if len(lost) > 1 or [s for s in case["spans"] if s["parent_id"] and s["parent_id"] not in {*ids, *lost}]:
        problems.append("a parent that does not exist")
    suspects = [s for s in case["spans"] if s["kind"] != "http"]
    if not 5 <= len(suspects) <= 10:
        problems.append(f"{len(suspects)} suspects, needs 5 to 10")
    if [s["name"] for s in suspects if s["status"] != "ok"]:
        problems.append("a suspect that is not ok")
    for key in ("title", "question", "answer_given", "answer_correct", "trace_id", "model", "sdk"):
        if not case.get(key):
            problems.append(f"missing {key}")
    if problems:
        raise ExportError(f"case {case.get('id')}: " + "; ".join(problems))


def write_case(path: Path, case: dict) -> None:
    validate_case(case)
    text = json.dumps(case, ensure_ascii=False, indent=1)
    check_leaks(text)
    path.parent.mkdir(exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")
