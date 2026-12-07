"""Export the gold layer of a kestrel-finance-dbt build to parquet for the agent.

Usage: python scripts/export_gold.py /path/to/kestrel-finance-dbt/kestrel.duckdb
(run `make all` in kestrel-finance-dbt first). The exported files are committed so
this repo works on its own; re-export whenever the dbt project changes.
"""

import sys
from pathlib import Path

import duckdb

TABLES = ["fct_budget_vs_actual", "fct_gl_monthly", "fct_pnl_consolidated",
          "ic_reconciliation", "audit_unmapped_accounts", "dim_entity", "dim_group_account"]
NAMES = {"fct_budget_vs_actual": "budget_vs_actual", "fct_gl_monthly": "gl_monthly",
         "fct_pnl_consolidated": "pnl_consolidated", "audit_unmapped_accounts": "unmapped_accounts"}

src = sys.argv[1] if len(sys.argv) > 1 else "../kestrel-finance-dbt/kestrel.duckdb"
out = Path(__file__).resolve().parents[1] / "data" / "gold"
out.mkdir(parents=True, exist_ok=True)
con = duckdb.connect(src, read_only=True)
for t in TABLES:
    name = NAMES.get(t, t)
    con.execute(f"copy (select * from gold.{t}) to '{out / name}.parquet' (format parquet)")
    n = con.execute(f"select count(*) from gold.{t}").fetchall()[0][0]
    print(f"{name:<20} {n:>6,} rows")
