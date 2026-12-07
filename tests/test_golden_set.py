from kestrel_agent.evals import ground_truth, load_cases

CATEGORIES = {"kpi", "compare", "variance", "close", "access", "out_of_scope"}


def test_cases_are_well_formed():
    cases = load_cases()
    assert len(cases) >= 20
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
