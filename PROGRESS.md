# Progress

Entry deadline: 28 Dec 2026, 13:29 IST. Publish target: 27 Dec, 20:00 IST.

## Status

The game, the five proofs and the Inspector are built. Results so far:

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

## Cases and their proof

Each step was corrected and replayed 5 times. The control replays the same step uncorrected.

| Case | Trace ID | Guilty step | Corrected | Control | Origin |
|---|---|---|---|---|---|
| 1 The Half-Hour | `2fd7acdf51124b499f7a667459c4d8f3` | `convert_time` | 5/5 | 0/5 | Planted |
| 2 The Tax Question | `9cb897d9b65642e1b8034703a54d5b8b` | Second model call | 5/5 | 0/5 | Natural, 10 of 10 runs |
| 3 The Perfect Alibi | `4279d8596bd24f9cb7ffc35c1425a417` | `find_document` | 5/5 | 0/5 | Planted |
| 4 The Unheard Verdict | `55d5bc8e11f9460f8a2d6ed3109cfa10` | Last model call | 5/5 | 0/5 | Natural, unedited Inspector v1 run |
| 5 The Empty Place | `2483bfe62c6e4b23948f1f1dda41a695` | Never recorded | 5/5 | 0/5 | Early close planted; lost span is the SDK's |

Case 3's other wrong-looking step, the refused read, was corrected too: 0/5. Case 4's proof is exact but small: the guilty
step is the last one, so correcting it is the whole repair.

## FestDesk with no faults

| Question | Right | Note |
|---|---|---|
| keynote | 16/16 | Seeds 1-6 and 100-109 |
| auditorium | 5/5 | |
| gate | 5/5 | |
| two quotes | 10/10 | |
| sound | 6/6 | Seeds 100-105 |
| stage | 7/10 | Says "within budget. It exceeds the budget by ₹11,500". Not used in a case |
| GST | 0/10 | Became Case 2 |

## Inspector v1: what its traces showed

| # | Observation | Traces | Change in v2 |
|---|---|---|---|
| 1 | It writes `accuse("S7", ...)` as text and never calls the tool. No run delivered a verdict | `55d5bc8e`, `93451e61`, `4e7ffce5`, every other run | A plain-text ending is sent back: "Text is not a verdict. Call the accuse tool." |
| 2 | It blames the last step, where the wrong answer shows, not the step where it began. In Case 3 it reads S2, S4, S6 and S8 and skips every tool | `4ca4005c`, `93451e61`, `4e7ffce5`, `4627220c` | The prompt asks for the earliest wrong step, and for tools to be read too, in order |
| 3 | In Case 5 it cannot see the gap: `list_spans` never says who called whom | `61fc1900`, `5c421ca5`, `f36979d5` | `list_spans` gives each span's caller, or says it is not in the trace |

## Inspector v2 and v3

- v2's reminder did not work. The model answered it by writing `accuse("S8", ...)` as text again, up to seven times in one run
  (`665f32c8`, `01eb7874`), until the 12-call limit.
- Ollama 0.30.6 ignores `tool_choice`: asked for a forced `accuse` call, the model still answered in prose. It does follow a JSON
  schema. v3 uses one for the reply after a plain-text ending, and the harness then runs the real `accuse` tool with it.
- Rules set after v2's first round and before any v3 score was seen: ten runs per case for every version, no version 4, every run counted.

- One v3 run on Case 1 (seed 1001) was stopped halfway because the laptop's battery was at 7%. It gave no verdict, is not in the log,
  and is repeated with the same seed.
- Times: the last v1 runs and the first v2 and v3 runs were on battery, where the GPU runs at about a quarter of its speed. Compare tokens
  and model calls, not seconds.

## Decisions that differ from the plan

- Model: `qwen3:4b-instruct-2507-q4_K_M` with an 8,192-token window (`models/Modelfile`). The stock tag has 4,096 and cuts input silently.
- Temperature 0.7, top_p 0.8 and a logged seed, not temperature 0. Ten runs at temperature 0 would be one run repeated.
- Export uses one Explore request with listed fields, not one request per span. It fails if message text arrives cut off.
- Web requests are markers on the floor, not suspects. Showing them as suspects would double every line-up.
- `list_volunteers` is a seventh FestDesk tool, needed by Case 5. Shifts are numbered, because the model noticed the word "morning".
- Case 3 asks what limit the rules set. As a yes-or-no question the model answered "Yes" and then "so it is not".
- Case 3's two distractions come after the guilty step, so they are innocent by order as well as by replay.
- Case 2 is a new question, about 18% GST. The planned number-format question never failed in the middle of a run.
- Line-ups may have 10 suspects, not 9, because Case 4 needs them.
- The SDK's stdlib integration is off. It recorded a helper process the OpenAI client starts.
- Every replay has a control: the same step, uncorrected.

## Findings

- Sentry keeps the type of an attribute. Search a boolean as `tags[verdict.correct,boolean]:false`; the plain form finds nothing.
- Case 5: the lost model span also stays active, so every later span names it as parent, and that parent is not in the trace.
- `sentry api` caches replies, so polling for a new trace repeats the first empty answer. `SENTRY_NO_CACHE=1` fixes it.
- Ollama's server keeps old prompts in memory, up to 8 GB. `runs/rounds.sh` unloads the model between rounds.
- Case 4's first wording said "Accuse span S7", but its own line-up has an S7. Six runs on that wording are in
  `results/superseded.jsonl`. They are not counted.
- Natural failures seen, usable for a second pack: `0ec880a92f4345668de7afa3beaadfc8` (skipped the converter, answered 14:00) and
  `861ddc2f60c04d3da103485ed1bdc89f` ("within budget... exceeds the budget").

## Known limits

- A grader made of patterns can pass a self-contradicting answer. One did, and now has a test. Read answers, not only counts.
