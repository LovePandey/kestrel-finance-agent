"""MCP server exposing the Kestrel gold layer as governed finance tools.

Run it for one role (stdio, for Claude Desktop / Claude Code / any MCP client):

    KESTREL_ROLE=controller_dach python -m kestrel_agent.server

Design:
  - Purpose-built tools first (KPIs, variance drivers, IC breaks, unmapped accounts) so
    the model rarely needs SQL, and every KPI uses one agreed definition.
  - run_sql as the escape hatch: guarded by sqlguard, executed against a database that
    only holds the caller's rows, capped at 500 rows.
  - Explicit, readable refusals: asking for another region's entity raises a ToolError
    the model can relay, rather than silently returning nothing.
  - Every call is audit-logged: role, tool, arguments, outcome, rows, milliseconds.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import os
import re
import threading
import time
from decimal import Decimal
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .sqlguard import MAX_ROWS, UnsafeQuery, guard
from .warehouse import ROLES, AccessDenied, Warehouse

# Governed KPI definitions: the same as the finance_kpis metric view in kestrel-lakehouse.
KPIS: dict[str, tuple[str, str]] = {
    "revenue": ("sum(actual) filter (where pl_line = 'Revenue')", "Actual revenue, EUR"),
    "budget_revenue": ("sum(budget) filter (where pl_line = 'Revenue')", "Budgeted revenue, EUR"),
    "operating_costs": ("sum(actual) filter (where pl_line <> 'Revenue')",
                        "Actual operating costs incl. COGS and suspense, EUR, positive"),
    "budget_operating_costs": ("sum(budget) filter (where pl_line <> 'Revenue')", "Budgeted operating costs, EUR"),
    "ebitda": ("sum(case when pl_line = 'Revenue' then actual else -actual end)", "Revenue minus operating costs, EUR"),
    "budget_ebitda": ("sum(case when pl_line = 'Revenue' then budget else -budget end)", "Budgeted EBITDA, EUR"),
    "ebitda_vs_budget": ("sum(case when pl_line = 'Revenue' then actual - budget else budget - actual end)",
                         "EBITDA minus budget EBITDA, EUR; positive is favourable"),
    "ebitda_margin_pct": ("100 * sum(case when pl_line = 'Revenue' then actual else -actual end)"
                          " / nullif(sum(actual) filter (where pl_line = 'Revenue'), 0)", "EBITDA / revenue, %"),
    "suspense_spend": ("coalesce(sum(actual) filter (where pl_line = 'Suspense'), 0)",
                       "Spend on unmapped local accounts, EUR; should be 0 at close"),
}
GROUPINGS = {
    "entity": "entity",
    "entity_name": "entity_name",
    "month": "strftime(period, '%Y-%m')",
    "quarter": "strftime(period, '%Y') || '-Q' || quarter(period)",
    "year": "year(period)",
    "line": "pl_line",
    "account": "account || ' ' || account_name",
}
KpiName = Literal[tuple(KPIS)]  # type: ignore[valid-type]
GroupBy = Literal[tuple(GROUPINGS)]  # type: ignore[valid-type]
PERIOD = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

CONVENTIONS = (
    "All amounts EUR. Actual and budget are in natural sign: revenue and costs are both positive. "
    "Intercompany is eliminated. 'Suspense' is spend on local accounts with no group mapping. "
    "Favourable variance is sign-aware: positive means better than budget for revenue and costs alike."
)


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return round(float(v), 2)
    if isinstance(v, float):
        return round(v, 2)
    if isinstance(v, dt.date | dt.datetime):
        return v.isoformat()
    return v


def _rows(cols: list[str], rows: list[tuple]) -> list[dict]:
    return [{c: _jsonable(v) for c, v in zip(cols, r, strict=True)} for r in rows]


def _period_bounds(period_from: str, period_to: str) -> tuple[dt.date, dt.date]:
    for p in (period_from, period_to):
        if not PERIOD.match(p):
            raise ToolError(f"Periods must be YYYY-MM, got '{p}'.")
    start = dt.date.fromisoformat(period_from + "-01")
    end = dt.date.fromisoformat(period_to + "-01")
    if end < start:
        raise ToolError("period_to is before period_from.")
    return start, end


def create_server(role_name: str | None = None, audit_path: str | None = None) -> MCPServer:
    role_name = role_name or os.environ.get("KESTREL_ROLE", "group_fpa")
    if role_name not in ROLES:
        raise SystemExit(f"Unknown role {role_name!r}; choose from {', '.join(ROLES)}")
    role = ROLES[role_name]
    wh = Warehouse(role)
    lock = threading.Lock()
    audit_path = audit_path or os.environ.get("KESTREL_AUDIT_LOG")

    server = MCPServer(
        name="kestrel-finance",
        version="0.1.0",
        instructions=(
            f"Kestrel Group finance data for role '{role.name}' ({role.description}). "
            f"Visible entities: {', '.join(role.entities)}. {CONVENTIONS} "
            "Prefer get_kpis and variance_drivers; use run_sql only when they can't answer. "
            "There is no cash, balance sheet, headcount or forecast data: say so rather than estimate."
        ),
    )
    server.audit: list[dict] = []  # type: ignore[attr-defined]

    def audited(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            t0, status, n = time.perf_counter(), "ok", None
            try:
                with lock:
                    result = fn(*args, **kwargs)
                n = len(result.get("rows", [])) if isinstance(result, dict) else None
                return result
            except (AccessDenied, UnsafeQuery, ValueError) as e:
                status = "denied" if isinstance(e, AccessDenied) else "rejected"
                raise ToolError(str(e)) from e
            except ToolError:
                status = "rejected"
                raise
            finally:
                entry = {"ts": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "role": role.name,
                         "tool": fn.__name__, "args": kwargs, "status": status, "rows": n,
                         "ms": round((time.perf_counter() - t0) * 1000, 1)}
                server.audit.append(entry)  # type: ignore[attr-defined]
                if audit_path:
                    with open(audit_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps(entry, default=str) + "\n")
        return wrapper

    @server.tool()
    @audited
    def list_entities() -> dict:
        """Entities this role can see, with currency, local chart of accounts, and the data
        range available. Call this first if you don't know which months have actuals."""
        cols, rows = wh.query("""
            select e.entity, e.entity_name, e.country, e.currency, e.local_chart,
                   strftime(min(b.period), '%Y-%m') as first_month,
                   strftime(max(b.period) filter (where b.actual <> 0), '%Y-%m') as latest_actual_month
            from dim_entity e left join budget_vs_actual b using (entity)
            group by all order by e.entity""")
        return {"role": role.name, "rows": _rows(cols, rows), "conventions": CONVENTIONS}

    @server.tool()
    @audited
    def get_kpis(
        metrics: list[KpiName],
        period_from: str,
        period_to: str,
        group_by: list[GroupBy] | None = None,
        entities: list[str] | None = None,
    ) -> dict:
        """Governed finance KPIs over an inclusive month range (YYYY-MM).

        metrics: any of revenue, budget_revenue, operating_costs, budget_operating_costs,
        ebitda, budget_ebitda, ebitda_vs_budget, ebitda_margin_pct, suspense_spend.
        group_by: any of entity, entity_name, month, quarter, year, line, account (empty = one total).
        entities: entity codes to include; omit for every entity this role can see."""
        start, end = _period_bounds(period_from, period_to)
        ents = wh.check_entities(entities)
        if not metrics:
            raise ToolError("Ask for at least one metric.")
        dims = [f"{GROUPINGS[g]} as {g}" for g in (group_by or [])]
        meas = [f"round({KPIS[m][0]}, 2) as {m}" for m in metrics]
        sql = (f"select {', '.join(dims + meas)} from budget_vs_actual "
               f"where period between ? and ? and entity in ({', '.join('?' for _ in ents)})")
        if dims:
            sql += f" group by all order by {', '.join(str(i + 1) for i in range(len(dims)))}"
        cols, rows = wh.query(sql, [start, end, *ents])
        return {"rows": _rows(cols, rows), "definitions": {m: KPIS[m][1] for m in metrics},
                "entities": ents, "period_from": period_from, "period_to": period_to}

    @server.tool()
    @audited
    def variance_drivers(
        period_from: str,
        period_to: str,
        top_n: int = 10,
        direction: Literal["adverse", "favourable", "both"] = "adverse",
        entities: list[str] | None = None,
    ) -> dict:
        """Biggest budget variances by entity and P&L line, sign-aware (negative favourable_variance
        is adverse for revenue and costs alike). Use for 'what drove the miss' questions."""
        start, end = _period_bounds(period_from, period_to)
        ents = wh.check_entities(entities)
        top_n = max(1, min(int(top_n), 50))
        having = {"adverse": "having favourable_variance < 0", "favourable": "having favourable_variance > 0",
                  "both": ""}[direction]
        order = "favourable_variance desc" if direction == "favourable" else "abs(favourable_variance) desc"
        cols, rows = wh.query(f"""
            select entity, entity_name, pl_line,
                   round(sum(actual), 2) as actual, round(sum(budget), 2) as budget,
                   round(sum(case when pl_line = 'Revenue' then actual - budget else budget - actual end), 2)
                       as favourable_variance
            from budget_vs_actual
            where period between ? and ? and entity in ({', '.join('?' for _ in ents)})
            group by all {having} order by {order} limit {top_n}""", [start, end, *ents])
        return {"rows": _rows(cols, rows), "direction": direction}

    @server.tool()
    @audited
    def ic_breaks(include_matched: bool = False) -> dict:
        """Intercompany management-fee reconciliation: holding income vs subsidiary expense, EUR,
        per subsidiary and month. By default only breaks (status other than 'matched')."""
        where = "" if include_matched else "where status <> 'matched'"
        cols, rows = wh.query(f"""
            select subsidiary, strftime(period_month, '%Y-%m') as month, holding_income_eur,
                   subsidiary_expense_eur, difference_eur, status
            from ic_reconciliation {where} order by period_month desc, subsidiary""")
        return {"rows": _rows(cols, rows)}

    @server.tool()
    @audited
    def unmapped_accounts() -> dict:
        """Local accounts posting into suspense because they have no group-account mapping.
        Empty means the chart-of-accounts mapping is complete."""
        cols, rows = wh.query("select * from unmapped_accounts order by amount_eur desc")
        return {"rows": _rows(cols, rows)}

    @server.tool()
    @audited
    def run_sql(query: str) -> dict:
        """Read-only SQL (DuckDB dialect) when the other tools can't answer. One SELECT over:
        budget_vs_actual(entity, entity_name, account, account_name, pl_line, period, budget, actual),
        gl_monthly(entity, period_month, group_account, pl_line, is_intercompany, currency, amount_local,
        amount_eur, pl_amount_eur, line_count, has_unmapped_lines), ic_reconciliation, unmapped_accounts,
        dim_entity, dim_group_account, and pnl_consolidated for group roles. Max 500 rows."""
        safe = guard(query, wh.tables)
        cols, rows = wh.query(safe)
        truncated = len(rows) > MAX_ROWS
        return {"rows": _rows(cols, rows[:MAX_ROWS]), "truncated": truncated}

    return server


def main() -> None:
    create_server().run("stdio")


if __name__ == "__main__":
    main()
