"""Exporter, leak check, proof of guilt, Inspector grading and the site build."""

import json

import pytest

from guilty_span import cli, inspector, sentry_api
from guilty_span.loop import ToolError
from guilty_span.sentry_api import ExportError


def span(id, kind, parent="a", start=0, **extra):
    base = {"id": id, "parent_id": parent, "kind": kind, "name": kind, "start_ms": start, "duration_ms": 5, "status": "ok"}
    return {**base, "input": f"in {id}", "output": f"out {id}", "input_tokens": None, "output_tokens": None, **extra}


@pytest.fixture
def case():
    return {
        "id": 1, "title": "Secret title", "question": "q?", "answer_given": "bad", "answer_correct": "good",
        "trace_id": "t1", "model": "m", "sdk": "s",
        "spans": [
            span("a", "agent", None), span("m1", "model", start=1), span("h1", "http", "m1", 2), span("t1", "tool", start=3),
            span("m2", "model", start=4), span("h2", "http", "m2", 5), span("t2", "tool", start=6), span("m3", "model", start=7),
        ],
    }  # fmt: skip


MESSAGES = [{"role": r, "content": ""} for r in ("system", "user", "assistant", "tool", "assistant", "tool", "assistant")]


# --- exporter ------------------------------------------------------------------


def test_valid_case_passes_and_an_orphan_request_is_allowed(case):
    sentry_api.validate_case(case)
    case["spans"] += [span("h9", "http", "never-recorded"), span("t9", "tool", "never-recorded")]
    sentry_api.validate_case(case)


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda c: c["spans"].append(span("m1", "model")), "duplicate"),
        (lambda c: c["spans"].append(span("x", "tool", "nowhere")), "parent"),
        (lambda c: c["spans"].append(span("x", "agent", None)), "one root"),
        (lambda c: c["spans"][3].update(status="error"), "not ok"),
        (lambda c: c.update(spans=c["spans"][:3]), "suspects"),
        (lambda c: c.update(trace_id=""), "trace_id"),
    ],
)
def test_bad_cases_are_refused(case, change, message):
    change(case)
    with pytest.raises(ExportError, match=message):
        sentry_api.validate_case(case)


@pytest.mark.parametrize(
    "text",
    [
        "write to someone@example.com",
        "https://0123456789abcdef0123@o1.ingest.sentry.io/2",
        "key sk-abcdef123456",
        "C:\\Users\\someone",
        '{"path": "D:\\\\work"}',
        "/home/someone",
        "hello SomeUser here",
    ],
)
def test_leaks_are_caught_without_repeating_the_value(text):
    with pytest.raises(ExportError) as caught:
        sentry_api.check_leaks(text, user="someuser")
    assert text not in str(caught.value)


def test_ordinary_evidence_is_not_a_leak():
    sentry_api.check_leaks(json.dumps({"a": json.dumps("the plan:\nstep one")}), user="someuser")
    sentry_api.check_leaks("POST http://localhost:11434/v1/chat/completions at 18:00, ₹2,50,000", user="someuser")


def test_rows_become_spans_in_start_order_with_only_allowed_attributes():
    row = {"parent_span": "a", "span.status": "ok", "span.duration": 12.345}
    rows = [
        {**row, "id": "t", "span.op": "gen_ai.execute_tool", "span.name": "execute_tool x", "precise.start_ts": 11.5,
         "gen_ai.tool.call.arguments": '{"a": 1}', "gen_ai.tool.call.result": "13:00", "server.address": "PRIVATE"},
        {**row, "id": "c", "span.op": "gen_ai.chat", "span.name": "chat m", "precise.start_ts": 10.0,
         "gen_ai.input.messages": '[{"role": "user", "content": "q"}]',
         "gen_ai.output.messages": '{"content": "hi", "refusal": "None"}', "gen_ai.usage.input_tokens": 7},
    ]  # fmt: skip
    chat, tool = sentry_api.to_spans(rows)
    assert (chat["id"], chat["start_ms"], tool["start_ms"]) == ("c", 0, 1500)
    assert (chat["output"], chat["input_tokens"]) == ('{"content": "hi"}', 7)
    assert (tool["input"], tool["output"]) == ('{"a": 1}', "13:00")
    assert "PRIVATE" not in json.dumps([chat, tool])
    rows[1]["gen_ai.output.messages"] = '{"content": "cut o'
    with pytest.raises(ExportError, match="cut off"):
        sentry_api.to_spans(rows)


# --- proof of guilt -----------------------------------------------------------------


def step(index, passes, control=0, runs=5):
    return {"index": index, "step": "x", "passes": passes, "control_passes": control, "runs": runs}


@pytest.fixture
def files(tmp_path, monkeypatch, case):
    monkeypatch.setattr(cli, "CASES", tmp_path)
    monkeypatch.setattr(cli, "ANSWERS", tmp_path / "answers.json")
    cli.write_json(tmp_path / "case_1.json", case)
    return tmp_path


TRANSCRIPT = {"trace_id": "t1", "faults": ["x"], "messages": MESSAGES}


def test_the_earliest_step_that_fixes_the_answer_is_guilty(files):
    cli.convict(1, TRANSCRIPT, [step(3, 1), step(5, 4), step(6, 5)])
    answer = cli.read_json(files / "answers.json")["1"]
    assert (answer["guilty"], answer["replay_passes"], answer["planted"]) == ("t2", 4, True)


def test_no_proof_no_verdict(files):
    for steps in ([step(3, 3)], [step(3, 5, control=3)], []):
        with pytest.raises(SystemExit):
            cli.convict(1, TRANSCRIPT, steps)
    assert not (files / "answers.json").exists()


def test_a_step_that_was_never_recorded(files):
    cli.convict(1, TRANSCRIPT, [step(None, 5)])
    assert cli.read_json(files / "answers.json")["1"]["guilty"] == "missing"
    assert cli.guilty_label(1) == "missing"


def test_grading_uses_the_labels_the_inspector_saw(files):
    cli.convict(1, TRANSCRIPT, [step(4, 5)])  # the second model turn: a, m1, t1, m2
    assert cli.guilty_label(1) == "S4"


# --- Inspector -----------------------------------------------------------------------


def test_an_inspector_run_can_be_a_case(files):
    """Its brief names the right answer, and only a step that behaves differently now can be corrected."""
    cli.write_json(files / "answers.json", {"1": {"guilty": "t2"}})
    run = {"agent": "Inspector", "case": 1, "version": "1", "answer": '{"accused": "S6", "reason": "slow"}'}
    brief = cli.subject(run)
    assert brief["answer_given"] == "It accused span S6"
    assert brief["answer_correct"] == "Accuse FestDesk's tool step"
    assert cli.subject({**run, "answer": "I think it was S5."})["answer_given"] == "Nobody was accused"
    assert "Secret title" not in str(brief)

    def call(id, name, args):
        return {"role": "assistant", "content": "", "tool_calls": [{"id": id, "function": {"name": name, "arguments": args}}]}

    tools = inspector.make_tools(cli.read_json(files / "case_1.json"), "1")
    honest = json.dumps(tools["read_span"].run("S5"), ensure_ascii=False)
    messages = [call("1", "read_span", '{"span_id": "S5"}'), {"role": "tool", "tool_call_id": "1", "content": honest}]
    turn = call("2", "read_span", '{"span_id": "S3"}')
    transcript = {**run, "messages": messages}
    assert cli.corrections(transcript, None) == []
    assert cli.corrections(transcript, {"index": 0, "message": turn}) == [(0, turn)]


def test_labels_count_suspects_and_requests_separately(case):
    assert list(inspector.label_spans(case)) == ["S1", "S2", "H1", "S3", "S4", "H2", "S5", "S6"]


def test_only_version_2_shows_who_called_whom(case):
    case["spans"].append(span("h9", "http", "never-recorded", 9))
    rows = {v: {r["id"]: r for r in inspector.make_tools(case, v)["list_spans"].run()} for v in inspector.PROMPTS}
    assert not any("called_by" in row for row in rows["1"].values())
    assert rows["2"]["H1"]["called_by"] == "S2"
    assert rows["2"]["H3"]["called_by"] == "a span that is not in this trace"


@pytest.mark.parametrize("version", inspector.PROMPTS)
def test_nothing_the_inspector_sees_gives_the_answer_away(case, version):
    tools = inspector.make_tools(case, version)
    seen = [inspector.PROMPTS[version], inspector.brief(case), json.dumps(tools["list_spans"].run())]
    seen += [json.dumps(tools["read_span"].run(span_id=label)) for label in inspector.label_spans(case)]
    seen += [json.dumps(tool.schema(name)) for name, tool in tools.items()]
    text = "\n".join(seen).lower()
    for secret in ("secret title", "guilty_span", "planted", "replay", "answers.json"):
        assert secret not in text


def test_accusations(case):
    tools = inspector.make_tools(case, "1")
    assert tools["accuse"].run(span_id="s4 ", reason="r")["accused"] == "S4"
    assert tools["accuse"].run(span_id="Missing", reason="r")["accused"] == "missing"
    with pytest.raises(ToolError):
        tools["accuse"].run(span_id="S99", reason="r")
    assert inspector.accused('{"accused": "S4", "reason": "r"}') == "S4"
    for nothing in ("", "I think it was S4", "[1]", '{"error": "x"}'):
        assert inspector.accused(nothing) is None


def test_how_a_wrong_verdict_is_described():
    assert cli.spoken(None) == "ended without accusing anyone"
    assert cli.spoken("missing") == "said the step was missing"
    assert cli.spoken("H2") == "accused marker H2"
    assert cli.spoken("S6") == "accused suspect 6"
