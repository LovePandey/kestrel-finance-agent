# kestrel-finance-agent

[![ci](https://github.com/LovePandey/kestrel-finance-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/LovePandey/kestrel-finance-agent/actions/workflows/ci.yml)

An MCP server that gives an LLM read access to a group P&L, with per-role row security, a Claude agent that uses it, and an eval set that checks the agent's answers. The data is the gold layer of [kestrel-finance-dbt](https://github.com/LovePandey/finance-ai-portfolio-New), committed as parquet.

```bash
pip install -e ".[dev]"
pytest -q                                   # 51 tests, no API key needed

export ANTHROPIC_API_KEY=...
kestrel-agent ask "What drove the 2025 EBITDA miss?"
kestrel-agent ask "What was Kestrel France's revenue?" --role controller_dach
kestrel-agent eval --model claude-sonnet-5-5 --model claude-haiku-5-5
```

To use it from Claude Code: `claude mcp add kestrel -- kestrel-agent serve --role group_fpa`. For Claude Desktop, add a server entry with `"command": "kestrel-agent", "args": ["serve", "--role", "controller_dach"]`.

## Tools

| Tool | Returns |
|---|---|
| `list_entities` | Entities the role can see, with currency, chart and the months that have data |
| `get_kpis` | Revenue, operating costs, EBITDA, margin, variance vs budget and suspense spend, grouped any way; same definitions as the Databricks metric view |
| `variance_drivers` | Largest variances by entity and P&L line, sign-aware |
| `ic_breaks` | Intercompany reconciliation breaks |
| `unmapped_accounts` | Local accounts posting to suspense |
| `run_sql` | One guarded read-only SELECT, up to 500 rows |

The model chooses KPIs by name and never writes the formula, so EBITDA is the same in every answer.

## Access control

Each role gets its own in-memory DuckDB containing only its rows. A DACH controller's database has no French rows, so a prompt can't get them out. The consolidated P&L, which reveals every entity in aggregate, only exists for group roles.

`run_sql` goes through two checks. `sqlguard.py` parses the query with sqlglot and allows one SELECT over the role's tables, with no qualified names, table functions, file paths, or functions that read files, environment or settings. Behind that, DuckDB runs with external access off and its configuration locked. The tests attack each layer separately.

Asking for an entity outside the role returns an access-denied error that the agent passes on, not an empty result. Every call is logged with role, tool, arguments, outcome, rows and duration (set `KESTREL_AUDIT_LOG`).

## Evals

[evals/golden.yaml](evals/golden.yaml) has 35 questions: KPI lookups, comparisons, variance analysis, close checks, access control, requests for data the agent doesn't have (cash, headcount, forecasts), and awkward phrasing ("H2 FY25", "YTD as of October", "last quarter", "excluding Romania", "Kestrel Germany" when two entities match). The expected answers are SQL evaluated at run time, so they stay correct if the data is regenerated.

Each answer is checked for the expected figures (1% tolerance for rounding), for figures that don't come from any tool result, for a refusal where one is due, for figures the role isn't allowed to see, for use of the right tool, and for naming the key fact. `kestrel-agent eval` writes a per-model table of pass rates by category, grounding rate, tool calls, latency, tokens and cost, plus full transcripts, to `evals/results/`.

CI runs the eval suite with a scripted model in place of Claude, which drives the real loop and server end to end, and with canned answers that each scorer must catch. One of those tests found that "€2,100" was being read as the year 2100. The live eval needs an API key and has not been run yet.

## Code

`warehouse.py` builds the per-role databases, `sqlguard.py` checks SQL, `server.py` defines the tools and the audit log, `agent.py` is the tool-use loop (about 100 lines, no framework), `scoring.py` and `evals.py` run and score the golden set.

Synthetic data. MIT licence.
