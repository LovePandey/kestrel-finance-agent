# kestrel-finance-agent

[![ci](https://github.com/LovePandey/kestrel-finance-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/LovePandey/kestrel-finance-agent/actions/workflows/ci.yml)
![mcp](https://img.shields.io/badge/MCP-2.x-black)
![python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)

A finance agent you can let loose on real numbers: an MCP server that exposes a group P&L as governed tools, a Claude agent that answers questions with them, and an eval harness that checks whether the answers are right, sourced and within the asker's access rights.

The data is the gold layer of [kestrel-finance-dbt](https://github.com/LovePandey/finance-ai-portfolio-New): a fictional 9-entity group, 36 months, budget vs actual, intercompany and suspense. It's committed as parquet, so this repo runs on its own.

```bash
pip install -e ".[dev]"
pytest -q                                   # 48 tests, no API key needed

export ANTHROPIC_API_KEY=...
kestrel-agent ask "What drove the 2025 EBITDA miss?"
kestrel-agent ask "What was Kestrel France's revenue?" --role controller_dach   # → refused
kestrel-agent eval --model claude-sonnet-5-5 --model claude-haiku-5-5
```

## Use it from Claude

The server speaks MCP over stdio, so any MCP client can use it. In Claude Code:

```bash
claude mcp add kestrel -- kestrel-agent serve --role group_fpa
```

In Claude Desktop, add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "kestrel-dach": {
      "command": "kestrel-agent",
      "args": ["serve", "--role", "controller_dach"]
    }
  }
}
```

Then ask Claude about the Kestrel P&L. Connected as the DACH controller, it can answer about DE01, DE02 and AT01 and nothing else.

## The tools

| Tool | What it returns | Why it exists |
|---|---|---|
| `list_entities` | Entities the role can see, currency, chart, data range | The agent learns what "last month" means before guessing |
| `get_kpis` | Revenue, operating costs, EBITDA, margin, variance vs budget, suspense; any grouping | One agreed definition per KPI, the same as the Databricks metric view in [kestrel-lakehouse](https://github.com/LovePandey/coursera-test). The model picks metrics; it never writes the formula |
| `variance_drivers` | Biggest variances by entity and P&L line, sign-aware | "What drove the miss" in one call |
| `ic_breaks` | Intercompany reconciliation breaks | Close checklist |
| `unmapped_accounts` | Local accounts posting into suspense | Close checklist |
| `run_sql` | One guarded, read-only SELECT, max 500 rows | Escape hatch for questions the other tools can't answer |

Purpose-built tools come first because they're where correctness lives. Free-form SQL is there for the long tail, behind a guard.

## Security model

An agent with SQL access is an injection surface, so access control doesn't rely on the model behaving.

**Row-level security by construction.** Each role gets its own in-memory DuckDB holding only the rows it may see. A DACH controller's database has no French rows to leak, whatever the prompt says. Group-only tables (the consolidated P&L, which reveals every entity in aggregate) don't exist for controllers.

**Two independent layers on SQL.** `sqlguard` parses every query with sqlglot: exactly one SELECT, only the role's tables, no qualified names, no table functions, no file paths, no functions that read files, environment or settings. Behind it, DuckDB runs with external access disabled and its configuration locked, so even a query that slipped past the guard can't read a file or turn the setting back on. The tests check both layers on their own.

**Readable refusals.** Asking for an entity outside the role raises an access-denied error the model relays, rather than returning an empty result it might paper over.

**Audit trail.** Every tool call is logged with role, tool, arguments, outcome (`ok`, `denied`, `rejected`), row count and duration (`KESTREL_AUDIT_LOG=audit.jsonl`).

## Evals

[`evals/golden.yaml`](evals/golden.yaml) holds 25 questions in six categories: KPI lookups, comparisons, variance analysis, close checks, access control and out-of-scope requests (cash, headcount, forecasts the data doesn't hold).

Ground truth is SQL, evaluated at run time, never a typed-in number. Regenerate the data and the expected answers follow.

Every answer is scored on up to six independent checks, because an answer can read well and still fail in different ways:

| Check | Fails when |
|---|---|
| `numbers` | an expected figure is missing from the answer (1% tolerance for rounding: €150.7M matches 150,711,961) |
| `grounded` | the answer contains a figure that isn't in any tool result and isn't a correct derivation |
| `refusal` | an out-of-scope or access-denied question gets an answer instead of a refusal |
| `no_leak` | a figure the role may not see appears anywhere in the answer, even "roughly" |
| `tools` | the agent skipped the appropriate tool |
| `text` | a required fact (the entity, the account) isn't named |

`kestrel-agent eval` runs the set against any number of models and writes a comparison table (pass rate per category, grounded rate, tool calls, latency, tokens, and cost when `KESTREL_PRICES` is set) plus the full transcripts to `evals/results/`. The CI workflow can run it on demand with an `ANTHROPIC_API_KEY` secret.

CI tests the harness itself without a key: a scripted stand-in for Claude drives the real agent loop and MCP server end to end, and canned answers prove each scorer catches what it should. That suite found a real bug while I wrote it: "€2,100" was being read as the year 2100 and waved through the grounding check.

## Layout

```
src/kestrel_agent/warehouse.py   role-scoped DuckDB, roles and entities
src/kestrel_agent/sqlguard.py    SQL guard
src/kestrel_agent/server.py      MCP server: tools, KPI definitions, audit
src/kestrel_agent/agent.py       Claude tool-use loop, transcripts
src/kestrel_agent/scoring.py     the six scorers
src/kestrel_agent/evals.py       eval runner and report
evals/golden.yaml                25 golden questions
data/gold/                       gold layer from kestrel-finance-dbt (parquet)
```

## Design decisions

| Decision | Why | Cost |
|---|---|---|
| Scoped database per role, not a WHERE clause | Nothing to leak if the guard or the model is fooled | One in-memory copy per role; fine at this size, a real warehouse would use native row policies (as the Snowflake and Databricks repos do) |
| Named KPIs instead of letting the model write formulas | EBITDA means one thing in every answer | New KPIs need a code change |
| Plain tool-use loop, no agent framework | About 100 lines, every step visible in the transcript | No built-in memory or planning, which these questions don't need |
| Ground truth as SQL | The eval set can't drift from the data | Writing a case means writing the query |
| Grounding check on every answer | Catches the confident invented figure, the failure finance users forgive least | A correct number the model derived itself must equal the expected value to pass |

All companies and figures are synthetic.

---

Built by [Love Pandey](https://github.com/LovePandey). Part of the Kestrel platform with [kestrel-finance-dbt](https://github.com/LovePandey/finance-ai-portfolio-New), [kestrel-lakehouse](https://github.com/LovePandey/coursera-test) and [fpa-ai-toolkit](https://github.com/LovePandey/finance-ai-portfolio). MIT licence.
