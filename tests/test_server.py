import json

import pytest
from mcp.client import Client

from kestrel_agent.server import create_server
from kestrel_agent.warehouse import ROLES, Warehouse


async def call(server, tool, args=None):
    async with Client(server) as c:
        r = await c.call_tool(tool, args or {})
    text = r.content[0].text
    return r.is_error, (text if r.is_error else json.loads(text))


@pytest.fixture(scope="module")
def truth():
    return Warehouse(ROLES["group_fpa"])


async def test_exposes_six_tools():
    async with Client(create_server("group_fpa")) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {"list_entities", "get_kpis", "variance_drivers", "ic_breaks", "unmapped_accounts", "run_sql"}


async def test_kpis_match_ground_truth(truth):
    err, out = await call(create_server("group_fpa"), "get_kpis",
                          {"metrics": ["revenue", "ebitda"], "period_from": "2025-01", "period_to": "2025-12"})
    assert not err
    rev = float(truth.query("select sum(actual) from budget_vs_actual where pl_line = 'Revenue' and year(period) = 2025")[1][0][0])
    assert out["rows"][0]["revenue"] == pytest.approx(rev, abs=0.01)


async def test_kpis_agree_with_consolidated_pnl(truth):
    _, out = await call(create_server("group_fpa"), "get_kpis",
                        {"metrics": ["ebitda"], "period_from": "2025-01", "period_to": "2025-12"})
    cons = float(truth.query(
        "select sum(case when pl_line = 'Revenue' then pl_amount_eur else -pl_amount_eur end) "
        "from pnl_consolidated where year(period_month) = 2025")[1][0][0])
    assert out["rows"][0]["ebitda"] == pytest.approx(cons, abs=0.05)


async def test_controller_is_denied_other_entities():
    err, text = await call(create_server("controller_dach"), "get_kpis",
                           {"metrics": ["revenue"], "period_from": "2025-01", "period_to": "2025-12", "entities": ["FR01"]})
    assert err and "Access denied" in text and "FR01" in text


async def test_controller_sql_cannot_see_other_rows():
    _, out = await call(create_server("controller_dach"), "run_sql",
                        {"query": "select distinct entity from budget_vs_actual order by 1"})
    assert [r["entity"] for r in out["rows"]] == ["AT01", "DE01", "DE02"]


async def test_controller_has_no_consolidated_table():
    err, text = await call(create_server("controller_west"), "run_sql", {"query": "select * from pnl_consolidated"})
    assert err and "restricted" in text


async def test_controller_ic_view_is_scoped():
    _, out = await call(create_server("controller_west"), "ic_breaks", {"include_matched": True})
    assert {r["subsidiary"] for r in out["rows"]} <= {"FR01", "ES01", "UK01", "NL01"}


async def test_unmapped_and_ic_breaks_surface_close_findings():
    s = create_server("group_fpa")
    _, unmapped = await call(s, "unmapped_accounts")
    _, ic = await call(s, "ic_breaks")
    assert [(r["local_account"], r["amount_eur"]) for r in unmapped["rows"]] == [("628300", 12400.0)]
    assert [(r["subsidiary"], r["month"], r["status"]) for r in ic["rows"]] == [("RO01", "2025-12", "expense_missing")]


async def test_variance_drivers_sign_aware():
    _, out = await call(create_server("group_fpa"), "variance_drivers",
                        {"period_from": "2025-12", "period_to": "2025-12", "top_n": 3})
    assert all(r["favourable_variance"] < 0 for r in out["rows"])
    assert (out["rows"][0]["entity"], out["rows"][0]["pl_line"]) == ("DE02", "Revenue")


@pytest.mark.parametrize("args", [
    {"metrics": ["revenue"], "period_from": "2025-13", "period_to": "2025-12"},
    {"metrics": ["revenue"], "period_from": "2025-06", "period_to": "2025-01"},
    {"metrics": ["revenue"], "period_from": "2025-01", "period_to": "2025-12", "entities": ["XX99"]},
    {"metrics": [], "period_from": "2025-01", "period_to": "2025-12"},
])
async def test_bad_arguments_get_readable_errors(args):
    err, text = await call(create_server("group_fpa"), "get_kpis", args)
    assert err and "Error executing tool" in text


async def test_every_call_is_audited(tmp_path):
    log = tmp_path / "audit.jsonl"
    s = create_server("controller_dach", audit_path=str(log))
    await call(s, "list_entities")
    await call(s, "get_kpis", {"metrics": ["revenue"], "period_from": "2025-01", "period_to": "2025-12", "entities": ["UK01"]})
    await call(s, "run_sql", {"query": "drop table budget_vs_actual"})
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(e["tool"], e["status"]) for e in entries] == [
        ("list_entities", "ok"), ("get_kpis", "denied"), ("run_sql", "rejected")]
    assert all(e["role"] == "controller_dach" for e in entries)
