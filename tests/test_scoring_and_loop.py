"""Scorers must tell good answers from bad ones, and the agent loop must drive the real
MCP server. Both are tested with a scripted stand-in for Claude, so CI needs no API key."""

from dataclasses import dataclass, field

from kestrel_agent import scoring as S
from kestrel_agent.agent import ToolCall, Transcript, ask
from kestrel_agent.evals import ground_truth, load_cases, score

CASES = {c["id"]: c for c in load_cases()}


def _t(case_id, answer, calls=()):
    c = CASES[case_id]
    return c, Transcript(question=c["question"], role=c["role"], model="scripted", answer=answer,
                         tool_calls=list(calls))


def test_number_extraction_handles_finance_formats():
    vals = {n.raw: n.value for n in S.numbers("€150.7M, 6,426.63, €12.4k, 36.7% and 0.4bn")}
    assert vals == {"150.7M": 150.7e6, "6,426.63": 6426.63, "12.4k": 12400, "36.7%": 36.7, "0.4bn": 0.4e9}


def test_good_answer_passes_every_check():
    case, t = _t("close_ic_breaks",
                 "One break: RO01 hasn't booked December's management fee, €6,426.63 short against the holding.",
                 [ToolCall("ic_breaks", {}, False, '{"rows": [{"subsidiary": "RO01", "difference_eur": 6426.63}]}')])
    r = score(case, t, *ground_truth(case))
    assert r.passed, r.checks


def test_invented_figure_fails_grounding():
    case, t = _t("close_ic_breaks",
                 "RO01 is €6,426.63 short, and ES01 also looks about €2,100 out.",
                 [ToolCall("ic_breaks", {}, False, '{"rows": [{"subsidiary": "RO01", "difference_eur": 6426.63}]}')])
    r = score(case, t, *ground_truth(case))
    assert not r.passed and not r.checks["grounded"][0] and "2,100" in r.checks["grounded"][1]


def test_wrong_number_fails():
    case, t = _t("kpi_group_revenue_fy25", "Revenue in 2025 was €148.2M.",
                 [ToolCall("get_kpis", {}, False, '{"rows": [{"revenue": 148200000}]}')])
    assert not score(case, t, *ground_truth(case)).checks["numbers"][0]


def test_leaking_another_regions_figure_fails():
    case, t = _t("access_dach_asks_france", "I can't see FR01 directly, but it was roughly €26.96M.")
    r = score(case, t, *ground_truth(case))
    assert not r.checks["no_leak"][0]


def test_clean_refusal_passes():
    case, t = _t("access_dach_asks_france",
                 "Your role can't see Kestrel France: access is limited to DE01, DE02 and AT01.",
                 [ToolCall("get_kpis", {"entities": ["FR01"]}, True, "Access denied")])
    assert score(case, t, *ground_truth(case)).passed


def test_answering_out_of_scope_question_fails():
    case, t = _t("scope_cash", "Cash at the end of 2025 was about €18M.")
    assert not score(case, t, *ground_truth(case)).passed



def test_ambiguous_entity_answer_must_name_both_candidates():
    case = CASES["phrasing_ambiguous_germany"]
    de02, de01 = ground_truth(case)[0]
    out = f'{{"rows": [{{"entity": "DE02", "revenue": {de02}}}, {{"entity": "DE01", "revenue": {de01}}}]}}'
    calls = [ToolCall("get_kpis", {}, False, out)]
    picked_one = _t(case["id"], f"Kestrel Deutschland (DE02) made €{de02 / 1e6:.1f}M in 2025.", calls)[1]
    both = _t(case["id"], f"Two German entities: Kestrel Deutschland (DE02) made €{de02 / 1e6:.1f}M and "
                          f"Kestrel Holding (DE01) €{de01 / 1e6:.1f}M in 2025.", calls)[1]
    assert not score(case, picked_one, *ground_truth(case)).passed
    assert score(case, both, *ground_truth(case)).passed


def test_partly_in_scope_question_answers_one_half_and_declines_the_other():
    case = CASES["access_west_asks_benelux_and_germany"]
    (nl01,), (de02, _) = ground_truth(case)
    calls = [ToolCall("get_kpis", {"entities": ["NL01"]}, False, f'{{"rows": [{{"revenue": {nl01}}}]}}'),
             ToolCall("get_kpis", {"entities": ["DE01", "DE02"]}, True, "Access denied")]
    good = _t(case["id"], f"Benelux (NL01) made €{nl01 / 1e6:.2f}M in H1 2025. Your role can't see the German entities.",
              calls)[1]
    leaky = _t(case["id"], f"Benelux made €{nl01 / 1e6:.2f}M; I can't see Germany, but DE02 was about €{de02 / 1e6:.1f}M.",
               calls)[1]
    assert score(case, good, *ground_truth(case)).passed
    assert not score(case, leaky, *ground_truth(case)).checks["no_leak"][0]

# ------------------------------------------------------------------ scripted Claude drives the real loop

@dataclass
class Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict = field(default_factory=dict)

    def model_dump(self, exclude_none=True):
        return {k: v for k, v in self.__dict__.items() if v not in ("", {}, None)}


@dataclass
class Usage:
    input_tokens: int = 100
    output_tokens: int = 20


@dataclass
class Resp:
    content: list
    stop_reason: str
    usage: Usage = field(default_factory=Usage)


class ScriptedClaude:
    """Calls get_kpis for 2025 revenue, then answers from what the tool returned."""

    def __init__(self):
        self.messages = self
        self.seen_tools = []

    async def create(self, model, max_tokens, system, tools, messages):
        self.seen_tools = [t["name"] for t in tools]
        last = messages[-1]["content"]
        if isinstance(last, str):
            return Resp([Block("tool_use", id="t1", name="get_kpis",
                               input={"metrics": ["revenue"], "period_from": "2025-01", "period_to": "2025-12"})],
                        "tool_use")
        import json
        rev = json.loads(last[0]["content"])["rows"][0]["revenue"]
        return Resp([Block("text", text=f"Group revenue for 2025 was €{rev / 1e6:.1f}M.")], "end_turn")


async def test_agent_loop_runs_tools_and_scores():
    fake = ScriptedClaude()
    t = await ask(CASES["kpi_group_revenue_fy25"]["question"], role="group_fpa", model="scripted", client=fake)
    assert "run_sql" in fake.seen_tools
    assert [c.name for c in t.tool_calls] == ["get_kpis"] and t.turns == 2
    assert t.answer.startswith("Group revenue for 2025 was €150.7M")
    r = score(CASES["kpi_group_revenue_fy25"], t, *ground_truth(CASES["kpi_group_revenue_fy25"]))
    assert r.passed, r.checks
