"""Role-scoped access to the Kestrel gold layer.

Every principal gets its own in-memory DuckDB that contains *only the rows it may see*.
Row-level security isn't a WHERE clause the agent could talk its way around: the other
entities' rows don't exist in the database the agent queries. After loading, external
file access is switched off and the configuration locked, so even a query that slipped
past the SQL guard couldn't read a file or attach another database.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import duckdb

GOLD_DIR = Path(os.environ.get("KESTREL_GOLD_DIR", Path(__file__).resolve().parents[2] / "data" / "gold"))
ALL_ENTITIES = ("DE01", "DE02", "AT01", "FR01", "ES01", "RO01", "UK01", "NL01", "CH01")

# table -> column that carries the entity (None = reference data, visible to all)
SCOPED_TABLES = {
    "budget_vs_actual": "entity",
    "gl_monthly": "entity",
    "ic_reconciliation": "subsidiary",
    "unmapped_accounts": "entity",
    "dim_entity": "entity",
    "dim_group_account": None,
}
GROUP_ONLY_TABLES = {"pnl_consolidated": None}  # group totals reveal every entity in aggregate


@dataclass(frozen=True)
class Role:
    name: str
    entities: tuple[str, ...]
    description: str

    @property
    def is_group(self) -> bool:
        return set(self.entities) == set(ALL_ENTITIES)


ROLES = {
    "group_fpa": Role("group_fpa", ALL_ENTITIES, "Group FP&A: all entities and the consolidated P&L"),
    "ai_reader": Role("ai_reader", ALL_ENTITIES, "Service role for AI applications: all entities"),
    "controller_dach": Role("controller_dach", ("DE01", "DE02", "AT01"), "Country controller, DACH"),
    "controller_west": Role("controller_west", ("FR01", "ES01", "UK01", "NL01"), "Country controller, West"),
}


class AccessDenied(Exception):
    """Raised when a request names entities outside the caller's scope."""


class Warehouse:
    def __init__(self, role: Role, gold_dir: Path = GOLD_DIR):
        self.role = role
        self.con = duckdb.connect(":memory:")
        tables = dict(SCOPED_TABLES) | (GROUP_ONLY_TABLES if role.is_group else {})
        allowed = ", ".join(f"'{e}'" for e in role.entities)
        for table, col in tables.items():
            src = (gold_dir / f"{table}.parquet").as_posix()
            where = f" where {col} in ({allowed})" if col else ""
            self.con.execute(f"create table {table} as select * from read_parquet('{src}'){where}")
        self.tables = frozenset(tables)
        # nothing outside these tables is reachable from here on
        self.con.execute("set enable_external_access = false")
        self.con.execute("set lock_configuration = true")

    def check_entities(self, entities: list[str] | None) -> list[str]:
        """Validate requested entities against the role. None means 'all I may see'."""
        if not entities:
            return list(self.role.entities)
        unknown = sorted(set(entities) - set(ALL_ENTITIES))
        if unknown:
            raise ValueError(f"Unknown entity code(s): {', '.join(unknown)}. Valid: {', '.join(ALL_ENTITIES)}")
        denied = sorted(set(entities) - set(self.role.entities))
        if denied:
            raise AccessDenied(
                f"Access denied: role '{self.role.name}' cannot see {', '.join(denied)}. "
                f"Visible entities: {', '.join(self.role.entities)}."
            )
        return list(entities)

    def query(self, sql: str, params: list | None = None, limit: int | None = None) -> tuple[list[str], list[tuple]]:
        cur = self.con.execute(sql, params or [])
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(limit) if limit else cur.fetchall()
        return cols, rows
