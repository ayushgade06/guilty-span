# Progress

## Milestone 0 (started 23 Dec 2026)

Done
- Sentry org and project `guilty-span` (US region), CLI signed in.
- Traced model call read back through the API: trace `cb395d10e55348c992d915aea30a965d`.
- The spans API returns the `http.client` span alongside `gen_ai.chat` (needed for Case 5).
- Tool calling, `qwen3:4b-instruct-2507-q4_K_M`, 3 tools offered, 4 questions x 4 runs:
  right tool 16/16, right arguments 12/12, right final answer 12/12 (time questions only), 1.2-6.0 s per run.

Decisions
- Use `qwen3:4b-instruct-2507-q4_K_M` instead of the planned `qwen3:8b`: already installed and passed the check.

Open
- DEV account: save a draft with an image (do not publish).
- Groq key (optional).

Known limits
- The tool check used easy, single-call questions and was not traced. Multi-step runs are untested.
