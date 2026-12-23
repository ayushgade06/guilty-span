"""The agent loop shared by FestDesk and the Inspector: tracing, limits and replay."""

import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import openai
import sentry_sdk
from sentry_sdk.integrations.stdlib import StdlibIntegration

SAMPLING = {"temperature": 0.7, "top_p": 0.8}  # Qwen's recommended settings for this model


class ToolError(Exception):
    """A tool refused the request. The message goes back to the model as a normal result."""


@dataclass
class Tool:
    run: Callable[..., object]
    description: str
    parameters: dict  # JSON-schema properties; every one is required

    def schema(self, name: str) -> dict:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.parameters,
                    "required": list(self.parameters),
                },
            },
        }


@dataclass
class Run:
    agent: str
    model: str
    seed: int
    messages: list[dict]
    trace_id: str = ""
    conversation_id: str = ""
    answer: str = ""
    outcome: str = "ok"  # ok | step_limit | rate_limited | error
    error: str = ""
    model_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    # Extra attributes for the root span once the run has been graded.
    grades: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def init_sentry(release: str, environment: str) -> None:
    """Without a DSN this is a no-op transport, which is what tests and replays use."""
    sentry_sdk.init(
        dsn=os.environ.get("SENTRY_DSN") or None,
        release=release,
        environment=environment,
        traces_sample_rate=1.0,  # every run is evidence, so nothing is sampled out
        # Traces get published: keep the machine name and user details out.
        server_name="local",
        # The OpenAI client starts a helper process to identify the OS. That is not part of the story.
        disabled_integrations=[StdlibIntegration()],
        data_collection={"user_info": False, "gen_ai": {"inputs": True, "outputs": True}},
    )


def client() -> openai.OpenAI:
    # The client itself waits for `retry-after` on 429s, up to max_retries times.
    return openai.OpenAI(
        base_url=os.environ["LLM_BASE_URL"], api_key=os.environ["LLM_API_KEY"], max_retries=3, timeout=180
    )


def traced_tool(name: str, tool: Tool, arguments: str) -> str:
    with sentry_sdk.start_span(
        name=f"execute_tool {name}",
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.description": tool.description,
            "gen_ai.tool.call.arguments": arguments,
        },
    ) as span:
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict) or set(args) != set(tool.parameters):
                raise ToolError(f"{name} takes exactly these arguments: {', '.join(tool.parameters) or 'none'}")
            result = tool.run(**args)
        except (ToolError, json.JSONDecodeError) as refused:
            result = {"error": str(refused)}
        except Exception as crash:
            span.status = "error"
            sentry_sdk.capture_exception(crash)
            result = {"error": f"{type(crash).__name__}: {crash}"}
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        span.set_attribute("gen_ai.tool.call.result", text)
        return text


def _pending(messages: list[dict]) -> list[dict]:
    """Tool calls from the latest assistant turn that have no result yet."""
    answered = set()
    for message in reversed(messages):
        if message["role"] == "tool":
            answered.add(message["tool_call_id"])
        elif message["role"] == "assistant":
            return [c for c in message.get("tool_calls") or [] if c["id"] not in answered]
        else:
            break
    return []


def run_agent(
    agent: str,
    messages: list[dict],
    tools: dict[str, Tool],
    *,
    seed: int,
    conversation_id: str,
    max_calls: int = 12,
    stop_tool: str | None = None,
    insist: str | None = None,
    enforce: bool = False,
    before: Callable[[Run], None] | None = None,
    grade: Callable[[Run], dict] | None = None,
) -> Run:
    """Continue `messages` until the model answers, `stop_tool` succeeds or the limit is hit.

    The list may start anywhere, including after an assistant turn whose tools have not run.
    That is all replay needs: keep a prefix, swap one message, continue.
    With `insist`, a reply in plain text does not end the run: that message is sent back instead.
    With `enforce` too, the next reply may only be arguments for `stop_tool`. A JSON schema does this, because
    Ollama 0.30.6 ignores `tool_choice`.
    """
    model = os.environ["LLM_MODEL"]
    run = Run(agent, model, seed, messages, conversation_id=conversation_id)
    schemas = [tool.schema(name) for name, tool in tools.items()]
    llm = client()
    started = time.perf_counter()
    question = next(m["content"] for m in messages if m["role"] == "user")

    with sentry_sdk.new_scope() as scope:
        scope.set_conversation_id(conversation_id)
        with sentry_sdk.start_span(
            name=f"invoke_agent {agent}",
            attributes={
                "sentry.op": "gen_ai.invoke_agent",
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": agent,
                "gen_ai.request.model": model,
                "gen_ai.input.messages": json.dumps([{"role": "user", "content": question}], ensure_ascii=False),
            },
        ) as root:
            run.trace_id = root.trace_id
            try:
                if before:
                    before(run)
                _loop(run, llm, tools, schemas, max_calls, stop_tool, insist, enforce)
            except openai.RateLimitError as limited:
                run.outcome, run.error = "rate_limited", str(limited)
            except openai.OpenAIError as failed:  # no invented fallback: the run fails
                run.outcome, run.error = "error", str(failed)
                root.status = "error"
            run.duration_ms = round((time.perf_counter() - started) * 1000)
            root.set_attribute(
                "gen_ai.output.messages",
                json.dumps([{"role": "assistant", "content": run.answer}], ensure_ascii=False),
            )
            if grade:
                run.grades = grade(run)
                for key, value in run.grades.items():
                    root.set_attribute(key, value)
    return run


def _loop(
    run: Run, llm: openai.OpenAI, tools: dict[str, Tool], schemas: list, max_calls: int, stop_tool, insist, enforce
) -> None:
    messages = run.messages
    while True:
        offer: dict = {"tools": schemas}
        for call in _pending(messages):
            name, arguments = call["function"]["name"], call["function"]["arguments"]
            tool = tools.get(name) or Tool(_unknown(name, tools), "unknown tool", {})
            result = traced_tool(name, tool, arguments if name in tools else "{}")
            run.tool_calls += 1
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            if name == stop_tool and '"error"' not in result:
                run.answer = result
                return
        last = messages[-1]
        if last["role"] == "assistant":
            run.answer = last["content"] or ""
            if not insist:
                return
            messages.append({"role": "user", "content": insist})
            if enforce:
                schema = tools[stop_tool].schema(stop_tool)["function"]["parameters"]
                offer = {"response_format": {"type": "json_schema", "json_schema": {"name": stop_tool, "schema": schema}}}
        if run.model_calls >= max_calls:
            run.outcome = "step_limit"
            return
        # The OpenAI integration creates the chat span; adding one here would double-count tokens.
        reply = llm.chat.completions.create(
            model=run.model, messages=messages, seed=run.seed + run.model_calls, **offer, **SAMPLING
        )
        run.model_calls += 1
        if reply.usage:
            run.input_tokens += reply.usage.prompt_tokens
            run.output_tokens += reply.usage.completion_tokens
        message = reply.choices[0].message
        turn: dict = {"role": "assistant", "content": message.content or ""}
        if message.tool_calls:
            turn["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in message.tool_calls
            ]
        if "response_format" in offer:  # the reply is the call's arguments, so make the call
            call = {"name": stop_tool, "arguments": turn["content"]}
            turn = {"role": "assistant", "content": "", "tool_calls": [{"id": f"enforced_{run.model_calls}", "type": "function", "function": call}]}
        messages.append(turn)


def _unknown(name: str, tools: dict[str, Tool]):
    def refuse():
        raise ToolError(f"There is no tool called {name}. Available: {', '.join(tools)}")

    return refuse


def replace_step(messages: list[dict], index: int, content: str | dict) -> list[dict]:
    """The transcript up to `index`, with that one step corrected. Later steps are discarded.

    A string replaces a tool result; a dict replaces an assistant turn. Sibling tool results
    from the same turn are kept, because they did not depend on the corrected one.
    """
    old = messages[index]
    if old["role"] != ("assistant" if isinstance(content, dict) else "tool"):
        raise ValueError(f"step {index} is a {old['role']} message")
    new = content if isinstance(content, dict) else {**old, "content": content}
    kept = [*messages[:index], new]
    if old["role"] == "tool":
        for message in messages[index + 1 :]:
            if message["role"] != "tool":
                break
            kept.append(message)
    return json.loads(json.dumps(kept))
