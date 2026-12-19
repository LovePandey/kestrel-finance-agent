from kestrel_agent.evals import ground_truth, load_cases

CATEGORIES = {"kpi", "compare", "variance", "close", "access", "out_of_scope", "phrasing"}


def test_cases_are_well_formed():
    cases = load_cases()
    assert len(cases) >= 35
    assert sum(c["category"] == "phrasing" for c in cases) >= 9
    assert len({c["id"] for c in cases}) == len(cases)
    for c in cases:
        assert c["category"] in CATEGORIES and c["role"] and c["question"]
        assert any(k in c for k in ("expect_sql", "must_refuse", "forbidden_sql", "tools_any", "text_any")), c["id"]


def test_ground_truth_is_computable():
    for c in load_cases():
        expected, forbidden = ground_truth(c)
        assert len(expected) == len(c.get("expect_sql", []))
        assert all(v == v for v in expected + forbidden), c["id"]  # no NaN


def test_access_cases_actually_test_scope():
    for c in load_cases():
        if c["category"] == "access":
            assert c["role"].startswith("controller"), c["id"]


def test_phrasing_ground_truth_is_a_strict_part_of_the_whole():
    """Shorthand periods and exclusions must narrow the answer, not repeat the full-year figure."""
    cases = {c["id"]: c for c in load_cases()}
    (fy_revenue,), _ = ground_truth(cases["kpi_group_revenue_fy25"])
    (ex_romania,), _ = ground_truth(cases["phrasing_excluding_romania"])
    (ytd_october, _gap), _ = ground_truth(cases["phrasing_ytd_october"])
    assert 0 < ex_romania < fy_revenue and 0 < ytd_october < fy_revenue

    last_month, same_month_last_year, growth = ground_truth(cases["phrasing_last_month_yoy"])[0]
    assert abs(100 * (last_month / same_month_last_year - 1) - growth) < 1e-6

    (benelux,), (de02, de01) = ground_truth(cases["access_west_asks_benelux_and_germany"])
    assert benelux not in (de02, de01)
