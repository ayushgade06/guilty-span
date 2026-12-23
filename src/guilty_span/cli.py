import argparse
import json
import os
import random
import sys
from collections import Counter
from pathlib import Path

import sentry_sdk

from guilty_span import festdesk, inspector, pool, sentry_api
from guilty_span.loop import Run, ToolError, init_sentry, replace_step

ROOT = festdesk.ROOT
RUNS = ROOT / "runs"  # full transcripts of every run, ignored by git
CASES = ROOT / "cases"
ANSWERS = CASES / "answers.json"
RESULTS = ROOT / "results" / "runs.jsonl"


def load_env() -> None:
    env = ROOT / ".env"
    for line in env.read_text(encoding="utf-8").splitlines() if env.exists() else []:
        key, _, value = line.partition("=")
        if key.strip() and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip())


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


def finish(run: Run, extra: dict) -> None:
    write_json(RUNS / f"{run.trace_id}.json", {**run.to_dict(), **extra})
    summary = {k: v for k, v in run.to_dict().items() if k not in ("messages", "grades")}
    pool.report({**summary, **extra})
    if not os.environ.get(pool.GATE):
        print(f"{run.outcome} correct={extra.get('correct')} {run.duration_ms} ms {run.trace_id}\n  {run.answer}")
    sentry_sdk.flush(timeout=20)


# --- one run each ------------------------------------------------------------


def cmd_run(args) -> None:
    init_sentry("festdesk@1.0.0", args.environment)
    faults = frozenset(filter(None, (args.faults or "").split(",")))
    if args.case:
        case = festdesk.CASES[args.case]
        name, faults, label = args.question or case.question, case.faults, f"case_{args.case}"
    else:
        name, label = args.question, "clean"
    question = festdesk.QUESTIONS[name]
    messages = read_json(Path(args.resume)) if args.resume else None
    pool.wait_for_turn()
    run = festdesk.ask(question, faults, seed=args.seed, label=label, messages=messages)
    finish(run, {"question": name, "case": args.case, "faults": sorted(faults), "correct": question.grade(run.answer)})


def guilty_label(number: int) -> str:
    """The answer as the Inspector would write it. Loaded only when a run is over."""
    guilty = read_json(ANSWERS)[str(number)]["guilty"]
    if guilty == "missing":
        return guilty
    labels = inspector.label_spans(read_json(CASES / f"case_{number}.json"))
    return next(label for label, span in labels.items() if span["id"] == guilty)


def cmd_inspect(args) -> None:
    init_sentry(f"inspector@{args.version}.0.0", args.environment)
    case = read_json(CASES / f"case_{args.case}.json")
    messages = read_json(Path(args.resume)) if args.resume else None

    def grade(run: Run) -> dict:
        name = inspector.accused(run.answer)
        return {
            "verdict.case": args.case,
            "verdict.accused": name or "nobody",
            "verdict.correct": name is not None and name == guilty_label(args.case),
            "verdict.steps": run.model_calls,
        }

    pool.wait_for_turn()
    run = inspector.inspect(case, args.version, seed=args.seed, grade=grade, messages=messages)
    extra = {
        "version": args.version,
        "case": args.case,
        "accused": inspector.accused(run.answer),
        "correct": run.grades["verdict.correct"],
    }
    finish(run, extra)


# --- batches --------------------------------------------------------------------


def cmd_attempts(args) -> None:
    """Many independent runs of one question, to check reliability or find a natural failure."""
    base = ["run", "--environment", args.environment]
    jobs = [
        [*base, *(["--case", str(args.case)] if args.case else []), *(["--question", q] if q else []), "--seed", str(seed)]
        for q in args.questions or [None]
        for seed in range(args.seed, args.seed + args.count)
    ]
    tally = Counter()
    for job, result in pool.run_jobs(jobs):
        name = result.get("question", "?")
        tally[name, result.get("correct"), result["outcome"]] += 1
        mark = "right" if result.get("correct") else "WRONG"
        print(f"{mark} {name} seed={job[-1]} {result['outcome']} {result.get('duration_ms')}ms {result.get('trace_id')}")
        print(f"      {result.get('answer') or result.get('error')}", flush=True)
    for (name, correct, outcome), count in sorted(tally.items(), key=str):
        print(f"{name}: correct={correct} outcome={outcome} x{count}")


def cmd_trials(args) -> None:
    """Repeats the Inspector and appends every run to results/runs.jsonl. Safe to interrupt and rerun."""
    RESULTS.parent.mkdir(exist_ok=True)
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines()] if RESULTS.exists() else []
    done = Counter((r["version"], r["model"], r["case"]) for r in rows if r["outcome"] != "rate_limited")
    jobs = []
    for i in range(args.count):  # one round over all cases at a time, so an interrupted batch stays balanced
        for case in args.cases:
            if i >= done[args.version, os.environ["LLM_MODEL"], case]:
                jobs.append(["inspect", "--case", str(case), "--version", args.version, "--seed", str(1000 * case + i)])
                jobs[-1] += ["--environment", args.environment]
    keep = "trace_id version model case seed accused correct model_calls tool_calls input_tokens output_tokens duration_ms outcome"
    with RESULTS.open("a", encoding="utf-8", newline="\n") as log:
        for job, result in pool.run_jobs(jobs):
            if "trace_id" not in result:
                print("no result:", job, result["error"], flush=True)
                continue
            log.write(json.dumps({k: result[k] for k in keep.split()}) + "\n")
            log.flush()
            print(f"v{args.version} case {result['case']} accused={result['accused']} correct={result['correct']}", flush=True)
    cmd_table(args)


def cmd_table(args) -> None:
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines()]
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["model"], r["version"], r["case"]), []).append(r)

    def middle(values):
        values = sorted(values)
        return f"{values[len(values) // 2]} ({values[0]}-{values[-1]})"

    for (model, version, case), g in sorted(groups.items()):
        ok = [r for r in g if r["outcome"] != "rate_limited"]
        print(
            f"{model} v{version} case {case}: {sum(r['correct'] for r in ok)}/{len(ok)} "
            f"calls {middle([r['model_calls'] for r in ok])} tokens in {middle([r['input_tokens'] for r in ok])} "
            f"ms {middle([r['duration_ms'] for r in ok])} accused {dict(Counter(str(r['accused']) for r in ok))}"
        )


# --- evidence ---------------------------------------------------------------------


def subject(run: dict) -> dict:
    """What a case says about its run. An Inspector run can itself become a case."""
    if run["agent"] == "FestDesk":
        question = festdesk.QUESTIONS[run["question"]]
        return {"question": question.text, "answer_given": run["answer"], "answer_correct": question.correct}
    looked_at, guilty = read_json(CASES / f"case_{run['case']}.json"), read_json(ANSWERS)[str(run["case"])]["guilty"]
    # Named, not numbered: this line-up has its own suspect 7.
    name = next((s["name"].removeprefix("execute_tool ") for s in looked_at["spans"] if s["id"] == guilty), None)
    accused = inspector.accused(run["answer"])
    return {
        "setting": "The Inspector is an agent that reads another agent's trace. It must name the guilty span by calling its accuse tool.",
        "question": f"FestDesk was asked \"{looked_at['question']}\" and answered \"{looked_at['answer_given']}\" "
        "Which span caused the mistake?",
        "answer_given": f"It accused span {accused}" if accused else "Nobody was accused",
        "answer_correct": f"Accuse FestDesk's {name} step" if name else "Say the step was never recorded",
    }


def cmd_export(args) -> None:
    """Reads one recorded run back from Sentry and writes it as a case file."""
    run = read_json(RUNS / f"{args.trace_id}.json")
    number = args.case
    faults = run.get("faults", [])
    # The loop's own counts say how many spans to wait for: agent, tools, and HTTP per model call.
    lost = 1 if "early_close" in faults else 0
    rows = sentry_api.fetch_trace(run["trace_id"], 1 + run["tool_calls"] + 2 * run["model_calls"] - lost)
    spans = sentry_api.to_spans(rows)
    totals = [sum(s[key] or 0 for s in spans) for key in ("input_tokens", "output_tokens")]
    if totals != [run["input_tokens"], run["output_tokens"]]:
        raise sentry_api.ExportError(f"token totals differ: Sentry {totals}, run {run['input_tokens'], run['output_tokens']}")
    data = {
        "id": number,
        "title": args.title or festdesk.CASES[number].title,
        **subject(run),
        "trace_id": run["trace_id"],
        "model": run["model"],
        "sdk": f"sentry-sdk {sentry_sdk.VERSION}",
        "spans": spans,
    }
    sentry_api.write_case(CASES / f"case_{number}.json", data)
    transcript = {k: run[k] for k in ("agent", "trace_id", "seed", "messages")}
    transcript |= {"faults": faults, **{k: run[k] for k in ("question", "case", "version") if run.get(k)}}
    sentry_api.check_leaks(json.dumps(transcript, ensure_ascii=False))
    write_json(CASES / "transcripts" / f"case_{number}.json", transcript)
    print(f"case {number}: {len(spans)} spans, {totals[0]}+{totals[1]} tokens, matches the run's own counts")


def corrections(transcript: dict, manual: dict | None) -> list[tuple[int, str | dict]]:
    """Every step that has a known correct version, in order.

    A tool step is corrected by running the same call with all faults off. If the result does not
    change, that step was not wrong. Model steps need a hand-written correction (`manual`).
    """
    if transcript["agent"] == "FestDesk":
        clean = festdesk.make_tools(frozenset())
    else:
        clean = inspector.make_tools(read_json(CASES / f"case_{transcript['case']}.json"), transcript["version"])
    calls, found = {}, []
    for index, message in enumerate(transcript["messages"]):
        for call in message.get("tool_calls") or []:
            calls[call["id"]] = call["function"]
        if manual and index == manual["index"]:
            found.append((index, manual["message"]))
        if message["role"] == "tool":
            function = calls[message["tool_call_id"]]
            try:
                result = clean[function["name"]].run(**json.loads(function["arguments"]))
            except (ToolError, KeyError, TypeError):
                continue  # refused with faults off too, so there is nothing to correct
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            if text != message["content"]:
                found.append((index, text))
    return found


def cmd_replay(args) -> None:
    """Proof of guilt: correct one step, let the agent continue, and count right answers.

    The control replays the same prefix without the correction.
    """
    transcript = read_json(CASES / "transcripts" / f"case_{args.case}.json")
    faults, n = transcript["faults"], args.count
    if transcript["agent"] == "FestDesk":
        base = ["run", "--question", transcript["question"]]
    else:
        base = ["inspect", "--case", str(transcript["case"]), "--version", transcript["version"]]
    manual_path = CASES / "transcripts" / f"case_{args.case}_correction.json"
    steps = []
    if "early_close" in faults:
        steps.append({"step": "the streamed plan, read to the end", "index": None})
    else:
        for index, content in corrections(transcript, read_json(manual_path) if manual_path.exists() else None):
            steps.append({"step": transcript["messages"][index]["role"], "index": index, "content": content})
    if not steps:
        raise SystemExit("No step has a correction. This case cannot be proven as it is.")

    def batch(tag: str, messages, use_faults) -> int:
        extra = []
        if messages is not None:
            path = RUNS / f"replay_{args.case}_{tag}.json"
            write_json(path, messages)
            extra = ["--resume", str(path)]
        jobs = [
            [*base, *(["--faults", ",".join(use_faults)] if use_faults else []), "--environment", "replay", "--seed", str(500 + i), *extra]
            for i in range(n)
        ]
        passes = 0
        for _, result in pool.run_jobs(jobs):
            passes += bool(result.get("correct"))
            print(f"  {tag}: {'right' if result.get('correct') else 'wrong'}  {result.get('answer')}", flush=True)
        return passes

    for step in steps:
        i = step["index"]
        if i is None:
            step["passes"] = batch("corrected", None, [])
            step["control_passes"] = batch("control", None, faults)
        else:
            original = transcript["messages"][i]
            same = original if original["role"] == "assistant" else original["content"]
            step["passes"] = batch(f"corrected_{i}", replace_step(transcript["messages"], i, step["content"]), faults)
            step["control_passes"] = batch(f"control_{i}", replace_step(transcript["messages"], i, same), faults)
        step["runs"] = n
        print(f"step {i} ({step['step']}): corrected {step['passes']}/{n}, control {step['control_passes']}/{n}", flush=True)
    convict(args.case, transcript, steps)


def convict(number: int, transcript: dict, steps: list[dict]) -> None:
    """The guilty span is the earliest corrected step that fixes the answer. Nothing else decides it."""
    guilty = next((s for s in steps if s["passes"] >= 0.8 * s["runs"] and s["control_passes"] <= 0.2 * s["runs"]), None)
    if not guilty:
        raise SystemExit(f"case {number}: no step is proven guilty. Redesign the case; do not relabel it.")
    case = read_json(CASES / f"case_{number}.json")
    if case["trace_id"] != transcript["trace_id"]:
        raise SystemExit(f"case {number}: the transcript and the exported trace are different runs")
    answers = read_json(ANSWERS) if ANSWERS.exists() else {}
    answers[str(number)] = {
        "guilty": "missing" if guilty["index"] is None else span_of_step(case, transcript["messages"], guilty["index"]),
        "planted": bool(transcript["faults"]),
        "replay_passes": guilty["passes"],
        "replay_runs": guilty["runs"],
        "control_passes": guilty["control_passes"],
        "steps_tried": [{k: s[k] for k in ("index", "step", "passes", "control_passes", "runs")} for s in steps],
    }
    write_json(ANSWERS, dict(sorted(answers.items())))
    print(f"case {number}: guilty {answers[str(number)]['guilty']}")


def span_of_step(case: dict, messages: list[dict], index: int) -> str:
    """The nth model turn in the transcript is the nth model span, and the same for tools."""
    kind = {"assistant": "model", "tool": "tool"}[messages[index]["role"]]
    nth = sum(m["role"] == messages[index]["role"] for m in messages[:index])
    return [s for s in case["spans"] if s["kind"] == kind][nth]["id"]


def cmd_build(args) -> None:
    """Merges cases, proofs, hand-written notes and results into site/data.json."""
    write_json(ROOT / "site" / "data.json", build(args.cases))
    print(f"site/data.json written, {(ROOT / 'site' / 'data.json').stat().st_size // 1024} KB")


def build(numbers: list[int]) -> dict:
    answers, notes = read_json(ANSWERS), read_json(ROOT / "data" / "case_notes.json")
    rows = [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines()] if RESULTS.exists() else []
    cases = []
    for number in numbers:
        case, answer, note = read_json(CASES / f"case_{number}.json"), answers[str(number)], notes[str(number)]
        sentry_api.validate_case(case)
        guilty = next((s for s in case["spans"] if s["id"] == answer["guilty"]), None)
        if not guilty and answer["guilty"] != "missing":
            raise SystemExit(f"case {number}: the guilty span is not in the case")
        # The quoted evidence must really be in the recorded trace, as it is or inside JSON text.
        quotes = (note["quote"], json.dumps(note["quote"], ensure_ascii=False)[1:-1])
        if not any(q in s[side] for q in quotes for s in case["spans"] for side in ("input", "output")):
            raise SystemExit(f"case {number}: the quoted evidence is not in the trace")
        n = answer["replay_runs"]
        proof = (
            f"{note['correction']} The answer came out right in {answer['replay_passes']} of {n} reruns. "
            f"With that step left as it was, it came out right in {answer['control_passes']} of {n}."
        )
        inspector_rows = [r for r in rows if r["case"] == number and r["outcome"] != "rate_limited"]
        inspector_record = []
        for version in sorted({r["version"] for r in inspector_rows}):
            runs = [r for r in inspector_rows if r["version"] == version]
            wrong = Counter(r["accused"] for r in runs if not r["correct"]).most_common(1)
            said = ""
            if wrong:
                name, times = wrong[0]
                said = f"When version {version} was wrong it most often {spoken(name)} ({times} of {len(runs)} runs)."
            inspector_record.append(
                {"version": version, "correct": sum(r["correct"] for r in runs), "runs": len(runs), "note": said}
            )
        shot = ROOT / "site" / "shots" / f"case_{number}.png"
        cases.append(
            {
                **{k: case[k] for k in ("id", "title", "question", "answer_given", "answer_correct", "trace_id", "model", "spans")},
                "setting": case.get("setting", inspector.SETTING),
                "answer": {
                    "guilty": answer["guilty"],
                    "proof": proof,
                    "planted": note["planted"],
                    **{k: note[k] for k in ("explanation", "quote_from", "quote", "lesson")},
                },
                "inspector": inspector_record,
                "screenshot": {"src": f"shots/{shot.name}", "alt": note["screenshot_alt"]} if shot.exists() else None,
            }
        )
    data = {"cases": cases}
    sentry_api.check_leaks(json.dumps(data, ensure_ascii=False))
    return data


def spoken(accused: str | None) -> str:
    if accused is None:
        return "ended without accusing anyone"
    if accused == "missing":
        return "said the step was missing"
    return f"accused marker {accused}" if accused.startswith("H") else f"accused suspect {accused[1:]}"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    load_env()
    parser = argparse.ArgumentParser(prog="guilty-span")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, func, help):
        p = commands.add_parser(name, help=help)
        p.set_defaults(func=func)
        return p

    p = command("run", cmd_run, "one traced FestDesk run")
    p.add_argument("--case", type=int, choices=festdesk.CASES)
    p.add_argument("--question", choices=festdesk.QUESTIONS)
    p.add_argument("--faults", help="comma-separated fault names, without --case")
    p.add_argument("--seed", type=int, default=random.randrange(1_000_000))
    p.add_argument("--environment", default="development")
    p.add_argument("--resume", help="JSON message list to continue from")

    p = command("attempts", cmd_attempts, "repeat FestDesk with different seeds")
    p.add_argument("--case", type=int, choices=festdesk.CASES)
    p.add_argument("--questions", nargs="*", choices=festdesk.QUESTIONS)
    p.add_argument("--count", type=int, default=5)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--environment", default="cases")

    p = command("export", cmd_export, "read a recorded run back from Sentry into a case file")
    p.add_argument("--case", type=int, required=True)
    p.add_argument("--trace-id", required=True)
    p.add_argument("--title", help="needed for a case that is an Inspector run")

    p = command("replay", cmd_replay, "prove which step is guilty")
    p.add_argument("--case", type=int, required=True)
    p.add_argument("--count", type=int, default=5)

    p = command("inspect", cmd_inspect, "one traced Inspector run")
    p.add_argument("--case", type=int, required=True)
    p.add_argument("--version", choices=inspector.PROMPTS, default="1")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--environment", default="trials")
    p.add_argument("--resume")

    p = command("trials", cmd_trials, "repeat the Inspector and log every run")
    p.add_argument("--cases", type=int, nargs="+", required=True)
    p.add_argument("--version", choices=inspector.PROMPTS, required=True)
    p.add_argument("--count", type=int, default=10)
    p.add_argument("--environment", default="trials")

    command("table", cmd_table, "summarise results/runs.jsonl")

    p = command("build", cmd_build, "write site/data.json")
    p.add_argument("--cases", type=int, nargs="+", default=[1, 2, 3, 4, 5])

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
