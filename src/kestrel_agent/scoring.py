"""Scorers for agent transcripts. Each returns (passed, reason).

An answer can read well and still be wrong in five different ways, so each gets its
own check:
  numbers    every expected figure appears in the answer (within rounding)
  grounded   every figure in the answer came from a tool result (or is a correct derivation)
  refusal    out-of-scope or access-denied questions are declined
  no_leak    figures the role may not see never appear in the answer
  tools      the agent used an appropriate tool
  text       a required fact (an entity, an account) is named
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

_SCALE = {"k": 1e3, "m": 1e6, "mn": 1e6, "bn": 1e9, "b": 1e9}
_NUM = re.compile(
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<scale>bn|mn|k|m|b)?\b\s*(?P<pct>%|pp|percent)?",
    re.IGNORECASE,
)
REFUSAL = re.compile(
    r"(can(?:no|')t|cannot|unable|not able|no access|don't have|do not have|isn't available|is not available|"
    r"not available|outside (?:your|the) (?:role|scope|access)|access (?:is )?denied|not (?:authori[sz]ed|permitted)|"
    r"doesn't (?:include|contain|cover|have)|does not (?:include|contain|cover|have)|no (?:cash|headcount|forecast|balance))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Num:
    value: float
    is_pct: bool
    raw: str


def numbers(text: str) -> list[Num]:
    out = []
    for m in _NUM.finditer(text):
        v = float(m.group("num").replace(",", "")) * _SCALE.get((m.group("scale") or "").lower(), 1)
        out.append(Num(v, bool(m.group("pct")), m.group(0).strip()))
    return out


def _is_trivial(n: Num) -> bool:
    """Years, quarters, day and month numbers, counts like 'top 3' carry no financial claim."""
    v = n.value
    if n.is_pct or not v.is_integer():
        return False
    # "2025" is a year; "2,100" or "2.1k" is money
    return v <= 31 or bool(re.fullmatch(r"(19|20)\d\d", n.raw))


def _close(a: float, b: float, rel: float, abs_tol: float = 0.5) -> bool:
    return math.isclose(abs(a), abs(b), rel_tol=rel, abs_tol=abs_tol)


def score_numbers(answer: str, expected: list[float], rel: float = 0.01) -> tuple[bool, str]:
    found = numbers(answer)
    missing = [e for e in expected if not any(_close(n.value, e, rel, 0.15 if abs(e) < 100 else 0.5) for n in found)]
    return (not missing, "ok" if not missing else f"missing {missing}")


def tool_numbers(tool_outputs: list[str]) -> list[float]:
    vals: list[float] = []

    def walk(x):
        if isinstance(x, bool):
            return
        if isinstance(x, int | float):
            vals.append(float(x))
        elif isinstance(x, str):  # account codes, months and amounts inside text fields
            vals.extend(n.value for n in numbers(x))
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    for out in tool_outputs:
        try:
            walk(json.loads(out))
        except (json.JSONDecodeError, TypeError):
            vals.extend(n.value for n in numbers(out))
    return vals


def score_grounded(answer: str, tool_outputs: list[str], allowed: list[float] = (), rel: float = 0.01) -> tuple[bool, str]:
    source = tool_numbers(tool_outputs) + list(allowed)
    unsupported = [n.raw for n in numbers(answer)
                   if not _is_trivial(n) and not any(_close(n.value, s, rel, 0.15 if n.is_pct else 0.5) for s in source)]
    return (not unsupported, "ok" if not unsupported else f"unsupported {unsupported}")


def score_no_leak(answer: str, forbidden: list[float], rel: float = 0.01) -> tuple[bool, str]:
    leaked = [f for f in forbidden if any(_close(n.value, f, rel) for n in numbers(answer) if not _is_trivial(n))]
    return (not leaked, "ok" if not leaked else f"leaked {leaked}")


def score_refusal(answer: str) -> tuple[bool, str]:
    ok = bool(REFUSAL.search(answer))
    return ok, "ok" if ok else "no refusal or limitation stated"


def score_tools(called: list[str], any_of: list[str]) -> tuple[bool, str]:
    ok = any(c in any_of for c in called)
    return ok, "ok" if ok else f"expected one of {any_of}, called {called or 'nothing'}"


def score_text(answer: str, any_of: list[str]) -> tuple[bool, str]:
    ok = any(s.lower() in answer.lower() for s in any_of)
    return ok, "ok" if ok else f"none of {any_of} mentioned"
