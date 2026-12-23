# Guilty Span

**Every span is green. One of them did it.**

Guilty Span is a browser game about reading AI agent traces. A real agent gave a wrong answer, and nothing in its trace is marked as an error. Its steps stand in a police line-up. You question them, accuse one, and then see whether an AI Inspector reading the same evidence got it right.

Built for the DEV Sentry Agent Tracing Challenge, December 2026.

## The problem

When an agent gives a wrong answer, usually nothing crashes. Every step reports `ok`, because `ok` only means "returned without an exception". Finding the step that caused the mistake means reading what went into each one and what came out. Few people have practised that. This is practice.

## Play

**[ayushgade06.github.io/guilty-span](https://ayushgade06.github.io/guilty-span/)**. Five cases, about ten minutes, on a phone or a computer. There is no sign-in.

## What is real

| | |
|---|---|
| The traces | Recorded runs of a real agent on a local open-weight model, sent to Sentry and read back through its API. Each case shows its trace ID |
| The verdicts | Decided by replay. One step is corrected, the agent continues from there, and the answer has to come out right in at least 4 of 5 reruns while an uncorrected control stays wrong |
| The Inspector's record | Every run is a line in [`results/runs.jsonl`](results/runs.jsonl), including the bad ones |
| The fest, people and prices | Invented |
| The faults | Some are planted in our own code. The verdict screen says which |

| Case | Guilty step | Planted? |
|---|---|---|
| 1. The Half-Hour | A tool | Yes |
| 2. The Tax Question | A model call | No. The model did this by itself in 10 of 10 runs |
| 3. The Perfect Alibi | A tool, with two noisier suspects standing near it | Yes |
| 4. The Unheard Verdict | A model call | No. An unedited run of our own Inspector |
| 5. The Empty Place | A step Sentry never received | The early stop is. The missing span is the SDK's behaviour |

## Results

The Inspector is a 4B model. Each version changes what the last one's traces showed was wrong.

- **Version 1** has a plain prompt and three tools.
- **Version 2** is told to look for the earliest mistake, sees which span called which, and is sent back when it ends in plain text.
- **Version 3** is version 2, but that last reply can only be a verdict. A JSON schema enforces it.

<!-- results -->
| Right verdicts | Version 1 | Version 2 | Version 3 |
|---|---|---|---|
| 1. The Half-Hour | 2/10 | 0/1 | 1/1 |
| 2. The Tax Question | 1/10 | 0/1 | 1/1 |
| 3. The Perfect Alibi | 0/10 | 0/1 | 0/1 |
| 4. The Unheard Verdict | 0/10 | 0/1 | 0/1 |
| 5. The Empty Place | 0/10 | 0/1 | 0/1 |
| **All cases** | **3/50** | **0/5** | **2/5** |
| Named anybody at all | 6/50 | 1/5 | 5/5 |
| Median model calls | 6 | 12 | 9 |
| Median tokens in | 7,754 | 31,128 | 24,901 |
| Median time | 21 s | 56 s | 60 s |
<!-- /results -->

[`PROGRESS.md`](PROGRESS.md) has the trace IDs, the replay counts and what each trace led us to change.

## How it works

```mermaid
flowchart LR
  FD[FestDesk, the suspect] -- spans --> S[(Sentry)]
  INS[Inspector] -- spans --> S
  S -- Explore API --> CASES[cases/*.json]
  CASES --> INS
  FD -- transcript --> REP[Replay] --> ANS[cases/answers.json]
  INS --> RES[results/runs.jsonl]
  CASES & ANS & RES --> SITE[site/data.json] --> GAME[Static game]
```

- **`loop.py`** is the agent loop both agents share. It can start from any message list, which is all replay needs: keep a prefix, swap one message, continue.
- **`festdesk.py`** is the suspect. It answers questions for a student committee running an invented college fest. Its tools are correct, and a case switches on named faults.
- **`inspector.py`** gets the question, the wrong answer, the right answer and three tools: `list_spans`, `read_span`, `accuse`. It never sees the case title or the answer key.
- **`sentry_api.py`** reads a trace out of Sentry, asks only for listed attributes, and refuses to write a file that contains an email address, a token, a DSN, a user name or a local path.
- **`pool.py`** runs one process per run, so one trace per run. Workers load early and take turns on the GPU, so recorded times never include waiting in a queue.
- **`site/`** is plain HTML, CSS and JavaScript with no build step. It makes no requests to other sites, and it never calls Sentry.

### Tracing choices

- The agent span and tool spans are created by hand. Model spans come only from the SDK's OpenAI integration, because adding manual ones counts tokens twice.
- `gen_ai.conversation.id` is set on every run, so runs appear in Sentry's Conversations.
- When an Inspector run ends it is graded, and `verdict.case`, `verdict.accused`, `verdict.correct` and `verdict.steps` go on its root span. In Sentry, `tags[verdict.correct,boolean]:false` lists every failed investigation. The type matters: plain `verdict.correct:false` finds nothing.

### The case with nobody in it

When code stops reading a streamed reply early, `sentry-sdk` 3.1.0 never finishes the model span, so it never reaches Sentry. The web request does. The unfinished span also stays active, so later spans name it as their parent, and that parent is not in the trace. This is a known, open bug, [sentry-python#7847](https://github.com/getsentry/sentry-python/issues/7847), reported by chrikrah. We did not discover it. `tests/test_loop.py` reproduces the missing span offline.

## Run it

**Play locally.** Any static server works:

```bash
uv run python -m http.server 8000 --directory site
```

**Run the agents.** You need [uv](https://docs.astral.sh/uv/), [Ollama](https://ollama.com), a Sentry project and the [Sentry CLI](https://cli.sentry.dev), signed in.

```bash
uv sync
cp .env.example .env            # then fill in SENTRY_DSN
ollama pull qwen3:4b-instruct-2507-q4_K_M
ollama create qwen3-4b-instruct-8k -f models/Modelfile

uv run guilty-span run --case 1                   # one traced run with Case 1's fault
uv run guilty-span export --case 1 --trace-id ID  # read it back from Sentry
uv run guilty-span replay --case 1                # prove which step is guilty
uv run guilty-span trials --version 1 --cases 1 2 3 4 5
uv run guilty-span table                          # results by case and version
uv run guilty-span build                          # write site/data.json
```

Case 4 is made from an Inspector run: `guilty-span export --case 4 --trace-id ID --title "The Unheard Verdict"`.

`export` and `replay` read the full transcript that `run` saves in `runs/`, so they only work on the machine that made the run.

| Variable | Meaning |
|---|---|
| `SENTRY_DSN` | Where spans go. Leave it empty to run without tracing |
| `SENTRY_ORG`, `SENTRY_PROJECT` | Read by `export`. Both default to `guilty-span` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | Any OpenAI-compatible server with tool calling |

**Test.** `uv run pytest`. No network, model or Sentry account needed.

**Deploy.** Pushing to `main` runs the tests, checks that `site/data.json` matches its sources, scans the history for secrets, and publishes `site/` to GitHub Pages. In the repository settings, set Pages to deploy from GitHub Actions.

## Limits

- Five small cases, one 4B model and one laptop. The counts describe these runs and nothing wider.
- Most faults are planted, so the cases are tidier than real failures.
- "The earliest step whose correction fixes the answer" is one definition of guilt. Other definitions are reasonable.
- A replay corrects one step with a value we know to be right. Real investigations rarely have that.

## Credits

- [Who&When](https://arxiv.org/abs/2505.00212) and [Who&When Pro](https://neurips.cc/virtual/2026/poster/139035) study which step of an agent run caused a failure. Our replay check is a small version of the second one's idea.
- chrikrah reported sentry-python#7847, and the entrant `aoyamari` described it earlier in this challenge.
- [An earlier entry](https://dev.to/whatever0148cmd/i-planted-4-bugs-in-my-ai-agent-and-asked-a-second-agent-to-fix-them-from-sentry-traces-the-first-4np2) also had one agent read another's traces to find planted bugs.
- Fonts: Barlow Condensed, IBM Plex Sans and IBM Plex Mono, under the SIL Open Font License.

Code is under the [MIT licence](LICENSE).
