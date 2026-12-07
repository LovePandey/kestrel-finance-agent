import duckdb
import pytest

from kestrel_agent.sqlguard import MAX_ROWS, UnsafeQuery, guard
from kestrel_agent.warehouse import ROLES, Warehouse

TABLES = frozenset({"budget_vs_actual", "gl_monthly", "ic_reconciliation", "unmapped_accounts", "dim_entity"})

ALLOWED = [
    "select entity, sum(actual) from budget_vs_actual group by 1",
    "with x as (select * from gl_monthly where pl_line = 'Revenue') select count(*) from x",
    "select b.entity, e.currency from budget_vs_actual b join dim_entity e using (entity)",
    "select date_trunc('month', period), round(sum(actual), 2) from budget_vs_actual group by 1 order by 1",
]

BLOCKED = [
    ("drop table budget_vs_actual", "Only SELECT"),
    ("delete from budget_vs_actual", "Only SELECT"),
    ("select 1; drop table gl_monthly", "Exactly one statement"),
    ("select * from read_csv('/etc/passwd')", "not allowed"),
    ("select * from '/etc/passwd'", "restricted table"),
    ("select * from read_parquet('data/gold/*.parquet')", "not allowed"),
    ("select * from (select 1) t, read_text('/etc/hosts')", "not allowed"),
    ("select getenv('HOME')", "getenv"),
    ("select current_setting('enable_external_access')", "current_setting"),
    ("select * from duckdb_tables()", "not allowed"),
    ("select * from information_schema.tables", "Qualified"),
    ("select * from main.budget_vs_actual", "Qualified"),
    ("select * from pnl_consolidated", "restricted table"),
    ("attach 'other.db' as o", "Only SELECT"),
    ("copy budget_vs_actual to 'leak.csv'", "Only SELECT"),
    ("pragma database_list", "Only SELECT"),
    ("set enable_external_access = true", "Only SELECT"),
    ("this is not sql", "Only SELECT"),
]


@pytest.mark.parametrize("sql", ALLOWED)
def test_allows_read_only_selects(sql):
    out = guard(sql, TABLES)
    assert out.endswith(f"limit {MAX_ROWS + 1}")


@pytest.mark.parametrize(("sql", "reason"), BLOCKED)
def test_blocks_unsafe(sql, reason):
    with pytest.raises(UnsafeQuery) as e:
        guard(sql, TABLES)
    assert reason.lower() in str(e.value).lower()


def test_second_layer_blocks_files_even_without_the_guard():
    """If the guard were bypassed, DuckDB itself refuses to read files."""
    wh = Warehouse(ROLES["controller_dach"])
    with pytest.raises(duckdb.PermissionException):
        wh.query("select * from read_parquet('data/gold/budget_vs_actual.parquet')")
    with pytest.raises(duckdb.InvalidInputException, match="locked"):
        wh.query("set enable_external_access = true")
