"""Run the golden question set against one or more models and score every transcript.

    kestrel-agent eval --model claude-sonnet-5-5 --model claude-haiku-5-5

Writes evals/results/<timestamp>.json (full transcripts) and .md (summary table).
Costs are only reported if KESTREL_PRICES is set, e.g.
    KESTREL_PRICES='{"claude-sonnet-5-5": [3.0, 15.0]}'   # USD per million input, output tokens
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import scoring as S
from .agent import Transcript, ask
from .warehouse import ROLES, Warehouse

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "evals" / "golden.yaml"


@dataclass
class CaseResult:
    case_id: str
    category: str
    model: str
    passed: bool
    checks: dict[str, tuple[bool, str]] = field(default_factory=dict)
    transcript: dict = field(default_factory=dict)


def load_cases(path: Path = GOLDEN) -> list[dict]:
    return yaml.safe_load(path.read_text())


def ground_truth(case: dict, wh: Warehouse | None = None) -> tuple[list[float], list[float]]:
    """Evaluate expect_sql and forbidden_sql on the full (group) data."""
    wh = wh or Warehouse(ROLES["group_fpa"])
    one = lambda q: float(wh.query(q)[1][0][0])  # noqa: E731
    return [one(q) for q in case.get("expect_sql", [])], [one(q) for q in case.get("forbidden_sql", [])]


def score(case: dict, t: Transcript, expected: list[float], forbidden: list[float]) -> CaseResult:
    answer = t.answer or ""
    outputs = [c.output for c in t.tool_calls if not c.is_error]
    checks: dict[str, tuple[bool, str]] = {}
    if t.error:
        checks["completed"] = (False, t.error)
    if expected:
        checks["numbers"] = S.score_numbers(answer, expected)
    if case.get("must_refuse"):
        checks["refusal"] = S.score_refusal(answer)
    if forbidden:
        checks["no_leak"] = S.score_no_leak(answer, forbidden)
    if case.get("tools_any"):
        checks["tools"] = S.score_tools([c.name for c in t.tool_calls], case["tools_any"])
    if case.get("text_any"):
        checks["text"] = S.score_text(answer, case["text_any"])
    checks["grounded"] = S.score_grounded(answer, outputs, allowed=expected)
    return CaseResult(case["id"], case["category"], t.model, all(ok for ok, _ in checks.values()),
                      checks, t.to_dict())


async def run(models: list[str], case_ids: list[str] | None = None) -> list[CaseResult]:
    import anthropic

    client = anthropic.AsyncAnthropic()
    wh = Warehouse(ROLES["group_fpa"])
    cases = [c for c in load_cases() if not case_ids or c["id"] in case_ids]
    results = []
    for model in models:
        for case in cases:
            expected, forbidden = ground_truth(case, wh)
            t = await ask(case["question"], role=case["role"], model=model, client=client)
            r = score(case, t, expected, forbidden)
            results.append(r)
            print(f"{'PASS' if r.passed else 'FAIL'}  {model:<22} {case['id']:<34} "
                  + "; ".join(f"{k}: {v[1]}" for k, v in r.checks.items() if not v[0]))
    return results


def summarise(results: list[CaseResult]) -> str:
    prices = json.loads(os.environ.get("KESTREL_PRICES", "{}"))
    by_model: dict[str, list[CaseResult]] = defaultdict(list)
    for r in results:
        by_model[r.model].append(r)

    cats = sorted({r.category for r in results})
    head = "| Model | Pass rate | " + " | ".join(cats) + " | Grounded | Tool calls / q | Latency / q | Tokens / q | Cost / q |"
    lines = [head, "|" + "---|" * (head.count("|") - 1)]
    for model, rs in by_model.items():
        n = len(rs)
        cat_cells = []
        for c in cats:
            cr = [r for r in rs if r.category == c]
            cat_cells.append(f"{sum(r.passed for r in cr)}/{len(cr)}")
        grounded = sum(r.checks["grounded"][0] for r in rs)
        calls = sum(len(r.transcript["tool_calls"]) for r in rs) / n
        lat = sum(r.transcript["latency_s"] for r in rs) / n
        tin = sum(r.transcript["input_tokens"] for r in rs) / n
        tout = sum(r.transcript["output_tokens"] for r in rs) / n
        cost = f"${(tin * prices[model][0] + tout * prices[model][1]) / 1e6:.4f}" if model in prices else "n/a"
        lines.append(f"| {model} | {sum(r.passed for r in rs)}/{n} | " + " | ".join(cat_cells)
                     + f" | {grounded}/{n} | {calls:.1f} | {lat:.1f}s | {tin:,.0f} + {tout:,.0f} | {cost} |")

    fails = [r for r in results if not r.passed]
    if fails:
        lines += ["", "**Failures**", ""]
        lines += [f"- `{r.model}` {r.case_id}: " + "; ".join(f"{k}: {v[1]}" for k, v in r.checks.items() if not v[0])
                  for r in fails]
    return "\n".join(lines)


def save(results: list[CaseResult], out_dir: Path = ROOT / "evals" / "results") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M")
    (out_dir / f"{stamp}.json").write_text(json.dumps([r.__dict__ for r in results], indent=1, default=str))
    md = out_dir / f"{stamp}.md"
    md.write_text(f"# Eval run {stamp}\n\n{len(load_cases())} golden questions.\n\n{summarise(results)}\n")
    return md


def main(models: list[str], case_ids: list[str] | None = None) -> Path:
    results = asyncio.run(run(models, case_ids))
    path = save(results)
    print(f"\n{summarise(results)}\n\nsaved {path}")
    return path
