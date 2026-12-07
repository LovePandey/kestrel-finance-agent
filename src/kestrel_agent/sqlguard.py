"""SQL guard for the agent's free-form query tool.

First line of defence; the role-scoped, file-access-disabled database in warehouse.py
is the second. A query passes only if it is a single read-only SELECT over the tables
the role may see, calls no table functions, and reads nothing by path.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

MAX_ROWS = 500

# DML/DDL/admin node types that must never appear anywhere in the tree
FORBIDDEN_NODES = tuple(
    getattr(exp, n) for n in (
        "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "TruncateTable",
        "Command", "Pragma", "Copy", "Attach", "Detach", "Set", "Use", "Grant", "Revoke", "Transaction",
        "Commit", "Rollback", "Describe", "LoadData", "Export",
    ) if hasattr(exp, n)
)


# functions that read files, environment, settings or catalog metadata
BLOCKED_FUNCTION_PREFIXES = (
    "read_", "getenv", "current_setting", "duckdb_", "pragma_", "glob", "sniff_",
    "query", "parquet_", "iceberg_", "delta_scan", "load_", "install_",
)


class UnsafeQuery(ValueError):
    pass


def guard(sql: str, allowed_tables: frozenset[str]) -> str:
    """Return a safe, row-limited version of `sql` or raise UnsafeQuery with the reason."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise UnsafeQuery(f"Could not parse SQL: {e}") from e
    if len(statements) != 1:
        raise UnsafeQuery("Exactly one statement is allowed.")
    tree = statements[0]

    if not isinstance(tree, exp.Query):
        raise UnsafeQuery("Only SELECT queries are allowed.")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeQuery(f"{type(node).__name__} is not allowed.")

    for fn in tree.find_all(exp.Func):
        fname = (fn.name if isinstance(fn, exp.Anonymous) else fn.sql_name()).lower()
        if fname.startswith(BLOCKED_FUNCTION_PREFIXES):
            raise UnsafeQuery(f"Function '{fname}' is not allowed.")

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise UnsafeQuery("Table functions and file paths are not allowed.")
        name = table.name.lower()
        if table.args.get("db") or table.args.get("catalog"):
            raise UnsafeQuery(f"Qualified table names are not allowed: {table.sql()}")
        if name in cte_names:
            continue
        if name not in allowed_tables:
            raise UnsafeQuery(f"Unknown or restricted table '{table.name}'. Allowed: {', '.join(sorted(allowed_tables))}.")

    return f"select * from ({tree.sql(dialect='duckdb')}) as q limit {MAX_ROWS + 1}"
