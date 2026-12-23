# Progress

Entry deadline: 28 Dec 2026, 13:29 IST. Publish target: 27 Dec, 20:00 IST.

## Status

| Milestone | State | Open |
|---|---|---|
| M0 Accounts | Done except | DEV draft with an image (owner). Groq key (optional) |
| M1 Loop and tracing | Built and tested | 5 clean runs per question on the final prompt |
| M2 Cases and proof | Cases 1, 3, 5 recorded and exported | Case 2, and all replays. **No verdict is proven yet** |
| M3 Inspector v1 | Built and tested | 10 runs on each case |
| M4 Inspector v2, Case 4 | Not started | Needs M3's failures |
| M5 Game | Built; played in headless Chromium at 1440 and 360 px with stand-in verdicts | Real verdicts, 768 px, keyboard pass, two human players |
| M6 Deploy and capture | CI and Pages workflow written | Repository, Sentry screenshots, GIF, video |
| M7 Post | Not started | Needs results |

## Blocked

- 23 Dec, 18:08: the laptop is on battery (29%). The GPU is held near 200-800 MHz, runs take 15-60 s instead of 6 s, and
  latency figures would be meaningless. All remaining model runs wait for mains power.

## Recorded cases

| Case | Trace ID | Seed | Answer given |
|---|---|---|---|
| 1 | `2fd7acdf51124b499f7a667459c4d8f3` | 4 | 13:00 in London |
| 3 | `9e020ef5f95f42e98183032959ffbc22` | 1 | Yes, 400 is within the limit of 450 |
| 5 | `bf78cf66881549d791ae11d3965dd9d2` | 1 | The morning volunteers |

These were made on battery, so their durations are slow. Re-record on mains power if the line-up should show normal ones.

## Decisions that differ from the plan

- Model: `qwen3:4b-instruct-2507-q4_K_M` with an 8,192-token window (`models/Modelfile`). The stock tag has 4,096 and cuts input silently.
- Temperature 0.7, top_p 0.8 and a logged seed, not temperature 0. Ten runs at temperature 0 would be one run repeated.
- Export uses one Explore request with listed fields, not one request per span. It fails if message text arrives cut off.
- Web requests are markers on the floor, not suspects. Showing them as suspects would double every line-up.
- `list_volunteers` is a seventh FestDesk tool, needed by Case 5. Shifts are numbered, because the model noticed the word "morning".
- Case 3 asks "We expect 400 people. Is that within the Main Auditorium's limit?". The planned wording gave answers that contradicted themselves.
- The SDK's stdlib integration is off. It recorded a helper process the OpenAI client starts.
- Every replay has a control: the same step, uncorrected.

## Findings

- Case 5: the lost model span also stays active, so every later span names it as parent, and that parent is not in the trace.
- Natural failures seen, usable for Case 2 or a second pack:
  - `15ab4ce5a6e84f2992bfd3316c5c2dcb`: skipped the converter and got 13:00 by its own arithmetic.
  - `0ec880a92f4345668de7afa3beaadfc8`: faults off, answered 14:00.
  - `cd0cb01ead2643459f57091a89a61e9f`: "within our budget. It exceeds the budget by ₹11,500."
- An untraced development run invented duty notes ("a flashlight and a water bottle") without opening the document.

## Known limits

- A grader made of patterns can pass a self-contradicting answer. One did, and now has a test. Read answers, not only counts.
