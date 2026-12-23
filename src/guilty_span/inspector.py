"""The Inspector: an agent that reads a recorded trace and names the span that caused the wrong answer.

It sees only the case file exported from Sentry. It never sees the case title or the answer key;
grading happens in cli.py after the run has ended.
"""

import json
import os

from guilty_span.loop import Run, Tool, ToolError, run_agent

PROMPT_V1 = """You are the Inspector. An AI agent gave a wrong answer, and nothing in its trace is marked as an error.
Find the span that caused the wrong answer.
Use list_spans to see the trace and read_span to see what went into a span and what came out.
When you are sure, call accuse with the span's id and a short reason.
If the step that caused the mistake was never recorded in the trace, accuse "missing"."""

# Each change answers something seen in version 1's traces. The trace IDs are in PROGRESS.md.
PROMPT_V2 = (
    PROMPT_V1
    + """
Read the spans in order from S1, tools as well as model calls, before you decide.
The guilty span is the earliest one that did something wrong with what it was given. Later spans often only repeat the mistake."""
)
# Version 2 sends INSIST back when the model ends in plain text. It did not work: the model wrote the call as text again.
# Version 3 is version 2 with that reply limited to a verdict by a JSON schema (`enforce` in loop.py).
INSIST = "Nobody has been accused yet. Text is not a verdict. Call the accuse tool."
VERDICT = "Give your verdict now: one short reason, and the id of the guilty span."


def label_spans(case: dict) -> dict[str, dict]:
    """Suspects are S1, S2... and HTTP requests H1, H2..., both in start order, as in the game."""
    labels, counts = {}, {"S": 0, "H": 0}
    for span in case["spans"]:
        letter = "H" if span["kind"] == "http" else "S"
        counts[letter] += 1
        labels[f"{letter}{counts[letter]}"] = span
    return labels


def make_tools(case: dict, version: str) -> dict[str, Tool]:
    labels = label_spans(case)

    ids = {span["id"]: label for label, span in labels.items()}

    def list_spans():
        rows = []
        for label, span in labels.items():
            row = {
                "id": label,
                "type": span["kind"],
                "name": span["name"],
                "start_ms": span["start_ms"],
                "duration_ms": round(span["duration_ms"]),
                "status": span["status"],
            }
            if version != "1" and span["parent_id"]:
                row["called_by"] = ids.get(span["parent_id"], "a span that is not in this trace")
            rows.append(row)
        return rows

    def find(span_id: str) -> dict:
        span = labels.get(span_id.strip().upper())
        if not span:
            raise ToolError(f"No span {span_id!r}. Spans: {', '.join(labels)}")
        return span

    def read_span(span_id: str):
        span = find(span_id)
        return {"id": span_id.strip().upper(), "input": span["input"], "output": span["output"]}

    def accuse(span_id: str, reason: str):
        if span_id.strip().lower() != "missing":
            find(span_id)
        return {"accused": span_id.strip().upper() if span_id.strip().lower() != "missing" else "missing", "reason": reason}

    span_id = {"span_id": {"type": "string", "description": "An id from list_spans"}}
    allowed = {"enum": [*labels, "missing"]} if version == "3" else {}
    return {
        "list_spans": Tool(list_spans, "List every span in the trace, in start order.", {}),
        "read_span": Tool(read_span, "Read a span's full input and output.", span_id),
        "accuse": Tool(
            accuse,
            "Name the span that caused the wrong answer. This ends the investigation.",
            {
                "span_id": {"type": "string", "description": 'An id from list_spans, or "missing"', **allowed},
                "reason": {"type": "string", "description": "One sentence"},
            },
        ),
    }


PROMPTS = {"1": PROMPT_V1, "2": PROMPT_V2, "3": PROMPT_V2}


SETTING = "FestDesk is an agent that helps a student committee in Pune, India, plan a fest for January 2027."


def brief(case: dict) -> str:
    return (
        f"{case.get('setting', SETTING)}\n"
        f"Question the agent was asked: {case['question']}\n"
        f"Answer it gave: {case['answer_given']}\n"
        f"Correct answer: {case['answer_correct']}"
    )


def inspect(case: dict, version: str, *, seed: int, grade, messages: list[dict] | None = None) -> Run:
    return run_agent(
        "Inspector",
        messages or [{"role": "system", "content": PROMPTS[version]}, {"role": "user", "content": brief(case)}],
        make_tools(case, version),
        seed=seed,
        conversation_id=f"insp_{version}_{os.urandom(6).hex()}",
        max_calls=12,
        stop_tool="accuse",
        insist={"1": None, "2": INSIST, "3": VERDICT}[version],
        enforce=version == "3",
        grade=grade,
    )


def accused(run_answer: str) -> str | None:
    """The accused label, or None when the run ended without an accusation."""
    try:
        verdict = json.loads(run_answer)
        return verdict["accused"] if isinstance(verdict, dict) else None
    except (json.JSONDecodeError, KeyError):
        return None
