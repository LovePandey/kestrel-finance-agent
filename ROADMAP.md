# Roadmap

Worked top to bottom, one item per pull request. Tick the box in the same PR that does the work.

- [ ] **Harder golden questions.** Add 10 cases on awkward phrasing: "H2", "YTD as of October", "last quarter", "excluding Romania", ambiguous entity names. Ground truth as SQL. Done when the golden-set tests pass with 35 cases.
- [ ] **Forecast tool.** A `get_forecast` tool reading a committed copy of kestrel-forecasting's `forecast.csv`, scoped by role like every other tool, with two eval cases (one allowed, one denied).
- [ ] **Per-session limits.** Cap tool calls per session and rows returned per session in the server, with a readable error when exceeded, an audit entry and tests.
- [ ] **Follow-up questions.** Support a short conversation history in `ask()` and add eval cases where the second question depends on the first ("and for DE02?").
