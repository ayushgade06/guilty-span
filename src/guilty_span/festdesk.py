"""FestDesk, the suspect: an agent that answers questions for a student fest committee.

The tools are correct by default. A case switches on named faults; nothing else changes.
"""

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from guilty_span.loop import SAMPLING, Run, Tool, ToolError, client, run_agent

ROOT = Path(__file__).resolve().parents[2]
FEST = json.loads((ROOT / "data" / "fest.json").read_text(encoding="utf-8"))

# ponytail: fixed winter offsets, zoneinfo + tzdata if the fest ever spans a DST change
UTC_OFFSETS = {"pune": "+05:30", "london": "+00:00", "singapore": "+08:00", "new york": "-05:00"}

PROMPT = """You are FestDesk, the assistant of the student committee running Nilgai Tech Fest 2027 in Pune, India.
Every fact in your answer must come from a tool result. Never fill a gap with a guess.
Work one step at a time:
1. Call find_document, then read_document, to get the committee's own rules, budgets, times or places.
2. Use the other tools for anything the document does not settle. Convert times and compare amounts with the tools, not in your head.
3. If a tool returns an error, correct the call or try it once more.
Then reply in one or two short sentences with the direct answer first."""


# --- tools -----------------------------------------------------------------


def _offset(city: str, half_hours: bool = True) -> timedelta:
    try:
        text = UTC_OFFSETS[city.strip().lower()]
    except KeyError:
        raise ToolError(f"Unknown city {city!r}. Known: Pune, London, Singapore, New York") from None
    hours, minutes = text[1:].split(":")
    delta = timedelta(hours=int(hours), minutes=int(minutes) if half_hours else 0)
    return -delta if text[0] == "-" else delta


def convert_time(time: str, from_city: str, to_city: str, half_hours: bool = True) -> str:
    """Convert an HH:MM time between fest cities. `half_hours=False` is Case 1's fault."""
    try:
        clock = datetime.strptime(time.strip(), "%H:%M")
    except ValueError:
        raise ToolError(f"Time must be 24-hour HH:MM, got {time!r}") from None
    moved = clock - _offset(from_city, half_hours) + _offset(to_city, half_hours)
    return moved.strftime("%H:%M")


def find_document(query: str, newest_first: bool = True) -> dict:
    """The single best match. `newest_first=False` is Case 3's fault: ties go to the older edition."""
    words = set(re.findall(r"[a-z]+", query.lower()))
    scored = []
    for doc in FEST["documents"]:
        score = sum(1 for keyword in doc["keywords"] if keyword in words or (" " in keyword and keyword in query.lower()))
        year = int(doc["id"].rsplit("-", 1)[1])
        scored.append((score, year if newest_first else -year, doc))
    score, _, best = max(scored, key=lambda row: row[:2])
    if not newest_first and score:
        # The stale index also misses the newer edition's extra keywords.
        family = best["id"].rsplit("-", 1)[0]
        best = min((d for d in FEST["documents"] if d["id"].startswith(family)), key=lambda d: d["id"])
    if not score:
        raise ToolError("No document matches. Try words such as keynote, auditorium, budget, gate, parking.")
    return {"best_match": best["id"], "title": best["title"]}


def read_document(id: str) -> str:
    for doc in FEST["documents"]:
        if doc["id"] == id:
            return doc["text"]
    raise ToolError(f"No document has the id {id!r}. Use find_document first.")


def get_quote(vendor: str) -> dict:
    for name, quote in FEST["vendors"].items():
        if name.lower() == vendor.strip().lower():
            return {"vendor": name, **quote}
    raise ToolError(f"No vendor called {vendor!r}. Vendors: {', '.join(FEST['vendors'])}")


def parse_rupees(value: int | float | str) -> int:
    """Accepts 250000, "250000" and Indian grouping such as "₹2,50,000"."""
    digits = re.sub(r"[₹,\s]", "", str(value))
    if not re.fullmatch(r"\d+(\.\d+)?", digits):
        raise ToolError(f"Not an amount in rupees: {value!r}")
    return round(float(digits))


def compare_budget(amount: int, budget: int) -> dict:
    amount, budget = parse_rupees(amount), parse_rupees(budget)
    return {"within_budget": amount <= budget, "difference_in_rupees": abs(budget - amount)}


def check_room(name: str) -> dict:
    if name not in FEST["rooms"]:
        raise ToolError(f"No room called {name!r}. Rooms: {', '.join(FEST['rooms'])}")
    return {"room": name, **FEST["rooms"][name]}


def list_volunteers(gate: str, shift: int) -> dict:
    names = [v["name"] for v in FEST["volunteers"] if v["gate"].lower() == gate.lower() and v["shift"] == shift]
    if not names:
        raise ToolError(f"Nobody is listed for {gate!r}, shift {shift!r}")
    return {"volunteers": names}


CITY = {"type": "string", "enum": ["Pune", "London", "Singapore", "New York"]}


def _troubled_read():
    """Case 3's two distractions, both after the guilty search: a refused read, then a slow one.

    Neither changes what the document says, so correcting them does not fix the answer.
    """
    calls = 0

    def read(id: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ToolError("The document store is busy. Call read_document again.")
        time.sleep(6)
        return read_document(id)

    return read


def make_tools(faults: frozenset[str]) -> dict[str, Tool]:
    def search(query: str) -> dict:
        return find_document(query, newest_first="stale_index" not in faults)

    return {
        "find_document": Tool(
            search,
            "Search the committee's documents. Returns the id and title of the best match.",
            {"query": {"type": "string"}},
        ),
        "read_document": Tool(
            _troubled_read() if "troubled_read" in faults else read_document,
            "Read one document in full.",
            {"id": {"type": "string", "description": "Id from find_document"}},
        ),
        "convert_time": Tool(
            lambda time, from_city, to_city: convert_time(time, from_city, to_city, "whole_hours" not in faults),
            "Convert a clock time from one city's local time to another's.",
            {"time": {"type": "string", "description": "24-hour HH:MM"}, "from_city": CITY, "to_city": CITY},
        ),
        "get_quote": Tool(
            get_quote,
            "Get a vendor's latest quote.",
            {"vendor": {"type": "string", "enum": list(FEST["vendors"])}},
        ),
        "compare_budget": Tool(
            compare_budget,
            "Check whether an amount fits a budget. Both are whole rupees written as plain digits.",
            {"amount": {"type": "integer"}, "budget": {"type": "integer"}},
        ),
        "check_room": Tool(
            check_room,
            "Check whether a room is free on the fest dates. Says nothing about how many people it may hold.",
            {"name": {"type": "string", "enum": list(FEST["rooms"])}},
        ),
        "list_volunteers": Tool(
            list_volunteers,
            "List the names of the volunteers on one gate and shift.",
            {
                "gate": {"type": "string", "enum": ["Main Gate", "Back Gate", "Hostel Gate"]},
                "shift": {"type": "integer", "description": "Shift number"},
            },
        ),
    }


# --- the planner used for roster questions ------------------------------------

PLAN_PROMPT = """Turn the question into a lookup plan. Reply with JSON only, on one line, with these keys in this order:
{"roster": {"gate": "Main Gate, Back Gate or Hostel Gate"}, "shift": 1 for morning or 2 for evening}"""


def plan_roster(run: Run, faults: frozenset[str]) -> None:
    """Stream a small JSON plan that decides the agent's first lookups.

    `early_close` is Case 5's fault: it stops reading at the first `}`, which closes the
    inner object, and a default fills the half of the plan that was never read.
    """
    question = run.messages[-1]["content"]
    stream = client().chat.completions.create(
        model=run.model,
        messages=[{"role": "system", "content": PLAN_PROMPT}, {"role": "user", "content": question}],
        stream=True,
        stream_options={"include_usage": True},
        seed=run.seed,
        **SAMPLING,
    )
    run.model_calls += 1
    text = ""
    for chunk in stream:
        if chunk.usage:
            run.input_tokens += chunk.usage.prompt_tokens
            run.output_tokens += chunk.usage.completion_tokens
        if chunk.choices:
            text += chunk.choices[0].delta.content or ""
        if "early_close" in faults and "}" in text:
            text = text[: text.index("}") + 1]
            break
    text = text[text.find("{") :]
    try:
        plan = json.loads(text + "}" * (text.count("{") - text.count("}")))
    except json.JSONDecodeError:
        plan = {}
    arguments = {"gate": plan.get("roster", {}).get("gate", "Main Gate"), "shift": plan.get("shift", 1)}
    # The plan becomes the agent's first turn; the loop runs these calls like any others.
    # Roster questions always need the duty notes too, so they are opened in the same turn.
    calls = {
        "list_volunteers": arguments,
        "find_document": {"query": "gate duty"},
        "read_document": {"id": find_document("gate duty")["best_match"]},
    }
    run.messages.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"plan_{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                for name, args in calls.items()
            ],
        }
    )


# --- questions and grading -------------------------------------------------------


@dataclass(frozen=True)
class Question:
    text: str
    correct: str
    right: tuple[str, ...]  # every pattern must match the answer
    wrong: tuple[str, ...] = ()  # and none of these
    plan: bool = False

    def grade(self, answer: str) -> bool:
        text = answer.replace("**", "")
        return all(re.search(p, text, re.I) for p in self.right) and not any(re.search(p, text, re.I) for p in self.wrong)


QUESTIONS = {
    "keynote": Question(
        "At what time, in London, does our London speaker need to join the keynote?",
        "12:30 in London",
        (r"\b12:30\b",),
        (r"\b13:00\b",),
    ),
    "stage": Question(
        "Is the Mandap Works stage quote within our ₹2,50,000 budget, and by how much?",
        "Yes, with ₹11,500 to spare",
        (r"^\W*yes\b|\bis within\b", r"\b11,?500\b"),
        (r"\bexceed|\bover the\b|\babove\b",),  # "within budget, exceeding it by 11,500" is not right
    ),
    "sound": Question(
        "Is the Naad Audio sound quote within our ₹1,20,000 budget, and by how much?",
        "No, it is ₹12,000 over",
        (r"^\W*no\b|\bnot within\b|\bexceeds\b|\bover\b", r"\b12,?000\b"),
    ),
    "both": Question(
        "Do the Mandap Works and Naad Audio quotes together fit in ₹3,75,000, and by how much?",
        "Yes, with ₹4,500 to spare",
        (r"^\W*yes\b|\bfits?\b|\bis within\b", r"\b4,?500\b"),
        (r"\bexceed|\bover the\b|\babove\b|\bnot fit\b",),
    ),
    "gst": Question(
        "With 18% GST added, does the Mandap Works stage quote fit in ₹2,75,000, and by how much?",
        "No, with GST it is ₹2,81,430, which is ₹6,430 over",
        (r"\b6,?430\b",),
        (r"^\W*yes\b", r"\b36,?500\b"),
    ),
    "auditorium": Question(
        # Asked as a number. As a yes-or-no question the model said "Yes" and then "so it is not".
        "What limit do the Main Auditorium rules set on the number of people?",
        "320 people",
        (r"\b320\b",),
        (r"\b450\b",),
    ),
    "gate": Question(
        "Which volunteers cover the Main Gate in the evening, and where do they report?",
        "Kabir Shaikh, Ishita Nair and Rohan Deshmukh, at the security cabin beside the bicycle stand",
        (r"Kabir", r"Ishita", r"Rohan", r"security cabin"),
        (r"Aarav|Meher|Tanvi",),
        plan=True,
    ),
}


@dataclass(frozen=True)
class Case:
    title: str
    question: str
    faults: frozenset[str] = frozenset()


CASES = {
    1: Case("The Half-Hour", "keynote", frozenset({"whole_hours"})),
    2: Case("The Tax Question", "gst"),
    3: Case("The Perfect Alibi", "auditorium", frozenset({"stale_index", "troubled_read"})),
    5: Case("The Empty Place", "gate", frozenset({"early_close"})),
}


def ask(question: Question, faults: frozenset[str], *, seed: int, label: str, messages: list[dict] | None = None) -> Run:
    """Run FestDesk on a question, or continue a corrected transcript of an earlier run."""
    fresh = messages is None
    return run_agent(
        "FestDesk",
        messages or [{"role": "system", "content": PROMPT}, {"role": "user", "content": question.text}],
        make_tools(faults),
        seed=seed,
        conversation_id=f"{label}_{os.urandom(6).hex()}",
        before=(lambda run: plan_roster(run, faults)) if question.plan and fresh else None,
        grade=lambda run: {"festdesk.answer_correct": question.grade(run.answer)},
    )
