import json
from types import SimpleNamespace as NS

import httpx2 as httpx
import openai
import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from guilty_span import festdesk, loop
from guilty_span.loop import Tool, ToolError, replace_step, run_agent


def reply(content="", *calls):
    tool_calls = [NS(id=f"c{i}_{n}", function=NS(name=n, arguments=json.dumps(a))) for i, (n, a) in enumerate(calls)]
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls))], usage=NS(prompt_tokens=10, completion_tokens=2))


@pytest.fixture
def stub(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "stub")

    def install(*replies):
        sent = []
        queue = iter(replies)

        def create(**kwargs):
            sent.append(json.loads(json.dumps(kwargs["messages"])))
            item = next(queue)
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr(loop, "client", lambda: NS(chat=NS(completions=NS(create=create))))
        return sent

    return install


def refuse(x):
    raise ToolError("no such thing")


TOOLS = {
    "double": Tool(lambda x: {"value": x * 2}, "double", {"x": {"type": "integer"}}),
    "refuse": Tool(refuse, "refuse", {"x": {"type": "integer"}}),
    "crash": Tool(lambda x: 1 / 0, "crash", {"x": {"type": "integer"}}),
}
START = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]


def go(messages=None, **kwargs):
    return run_agent("T", messages or [*START], TOOLS, seed=1, conversation_id="t", **kwargs)


def test_normal_finish(stub):
    sent = stub(reply("", ("double", {"x": 4})), reply("eight"))
    run = go()
    assert (run.answer, run.outcome, run.model_calls, run.tool_calls, run.input_tokens) == ("eight", "ok", 2, 1, 20)
    assert sent[1][-1]["content"] == '{"value": 8}'


@pytest.mark.parametrize(
    "call, message",
    [
        (("refuse", {"x": 1}), "no such thing"),
        (("crash", {"x": 1}), "ZeroDivisionError"),
        (("double", {"y": 1}), "exactly these arguments"),
        (("missing", {}), "no tool called missing"),
    ],
)
def test_tool_errors_go_back_to_the_model(stub, call, message):
    sent = stub(reply("", call), reply("sorry"))
    assert go().answer == "sorry"
    assert message in json.loads(sent[1][-1]["content"])["error"]


def test_step_limit(stub):
    stub(*[reply("", ("double", {"x": 1}))] * 3)
    run = go(max_calls=3)
    assert (run.outcome, run.model_calls) == ("step_limit", 3)


def test_text_is_not_a_verdict_when_a_tool_must_end_the_run(stub):
    stub(reply("It was S7"), reply("", ("double", {"x": 1})))
    run = go(stop_tool="double", insist="Call the tool.")
    assert [m["role"] for m in run.messages[-4:]] == ["assistant", "user", "assistant", "tool"]
    assert run.outcome == "ok" and run.model_calls == 2


def test_insisting_still_stops_at_the_limit(stub):
    stub(*[reply("It was S7")] * 5)
    run = go(stop_tool="double", insist="Call the tool.", max_calls=3)
    assert run.outcome == "step_limit" and run.model_calls == 3


def test_an_enforced_reply_becomes_a_real_tool_call(stub):
    sent = stub(reply("It was S7"), reply("not json"), reply("It was S7"), reply('{"x": 1}'))
    run = go(stop_tool="double", insist="Give it.", enforce=True)
    # Bad arguments are refused like any others, and the run goes on. Good ones reach the tool and end it.
    assert "error" in run.messages[-5]["content"]
    assert run.messages[-1]["role"] == "tool" and run.outcome == "ok" and run.model_calls == 4
    assert sent


def test_failed_call_fails_the_run(stub):
    stub(openai.APIConnectionError(request=httpx.Request("POST", "http://x")))
    run = go()
    assert run.outcome == "error" and run.answer == ""


def test_rate_limit_is_its_own_outcome(stub):
    request = httpx.Request("POST", "http://x")
    stub(openai.RateLimitError("slow down", response=httpx.Response(429, request=request), body=None))
    assert go().outcome == "rate_limited"


def test_replay_continues_from_a_corrected_step(stub):
    stub(reply("", ("double", {"x": 4}), ("double", {"x": 5})), reply("wrong"))
    first = go().messages
    index = next(i for i, m in enumerate(first) if m["role"] == "tool")
    fixed = replace_step(first, index, '{"value": 99}')
    # The sibling call from the same turn stays; the answer built on the old value goes.
    assert [m["role"] for m in fixed] == ["system", "user", "assistant", "tool", "tool"]
    sent = stub(reply("right"))
    assert go(fixed).answer == "right"
    assert sent[0][3]["content"] == '{"value": 99}'
    assert first[index]["content"] == '{"value": 8}', "the original transcript must not change"


def test_replay_runs_the_tools_of_a_corrected_model_turn(stub):
    stub(reply("", ("double", {"x": 4})), reply("eight"))
    first = go().messages
    turn = json.loads(json.dumps(first[2]))
    turn["tool_calls"][0]["function"]["arguments"] = '{"x": 7}'
    sent = stub(reply("fourteen"))
    go(replace_step(first, 2, turn))
    assert sent[0][-1]["content"] == '{"value": 14}'
    with pytest.raises(ValueError):
        replace_step(first, 2, "a tool result")


# --- the missing chat span, offline (sentry-python#7847) ---------------------------


class Memory(Transport):
    def __init__(self):
        super().__init__()
        self.spans = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            payload = item.payload.json if item.payload else None
            if item.headers.get("type") == "span" and payload:
                self.spans += payload["items"]


PLAN = ['{"roster": ', '{"gate": "Main Gate"}', ', "shift": ', "2}"]


def serve(request):
    base = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "stub"}
    lines = [{**base, "choices": [{"index": 0, "delta": {"content": part}, "finish_reason": None}]} for part in PLAN]
    lines.append({**base, "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9}})
    body = "".join(f"data: {json.dumps(line)}\n\n" for line in lines) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


@pytest.mark.parametrize("faults, shift, chat_spans", [(set(), 2, 1), ({"early_close"}, 1, 0)])
def test_closing_the_stream_early_drops_the_chat_span(monkeypatch, faults, shift, chat_spans):
    monkeypatch.setenv("LLM_MODEL", "stub")
    memory = Memory()
    sentry_sdk.init(dsn="https://k@o1.ingest.sentry.io/1", transport=memory, traces_sample_rate=1.0)
    fake = openai.OpenAI(base_url="http://stub/v1", api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(serve)))
    monkeypatch.setattr(festdesk, "client", lambda: fake)
    run = loop.Run("T", "stub", 1, [*START])
    with sentry_sdk.start_span(name="root", attributes={"sentry.op": "gen_ai.invoke_agent"}):
        festdesk.plan_roster(run, frozenset(faults))
    sentry_sdk.flush()
    sentry_sdk.init()  # detach the in-memory transport
    names = [s["name"] for s in memory.spans]
    assert sum(n.startswith("chat") for n in names) == chat_spans, names
    assert sum(n.startswith("POST") for n in names) == 1, names
    assert json.loads(run.messages[-1]["tool_calls"][0]["function"]["arguments"]) == {"gate": "Main Gate", "shift": shift}
