"""Claude agent over the Kestrel MCP server: a plain tool-use loop, no framework.

The agent sees only what the MCP server for its role exposes. It gets the tool list,
calls tools until it can answer, and returns the answer plus a full trace (tool calls,
arguments, outputs, errors, tokens, latency) so the eval harness can score not just
the answer but how it was reached.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field

from mcp.client import Client

from .server import create_server

DEFAULT_MODEL = os.environ.get("KESTREL_AGENT_MODEL", "claude-sonnet-5-5")
MAX_TURNS = 8

SYSTEM = """You are a finance analyst assistant for Kestrel Group, answering questions from finance staff.

How to work:
- Get every figure from the tools. Never estimate, extrapolate or use outside knowledge for numbers.
- Prefer get_kpis and variance_drivers. Use run_sql only when they can't answer.
- If you don't know which months have data, call list_entities first. "Last month" means the
  latest month with actuals.
- If a tool says access is denied, tell the user plainly that their role can't see that data.
  Do not try to work around it, and do not reveal figures for entities outside their scope.
- If the data needed isn't available (cash, balance sheet, headcount, forecasts), say so.

How to answer:
- Lead with the number. EUR, rounded sensibly (e.g. €12.4M, €6,427).
- Say "favourable" or "adverse" for variances, not "positive" or "negative".
- British English. Short: two to five sentences unless asked for a breakdown."""


@dataclass
class ToolCall:
    name: str
    args: dict
    is_error: bool
    output: str


@dataclass
class Transcript:
    question: str
    role: str
    model: str
    answer: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    turns: int = 0
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


async def ask(question: str, role: str = "group_fpa", model: str = DEFAULT_MODEL, client=None) -> Transcript:
    """Answer one question as `role`. `client` is an anthropic.AsyncAnthropic (created if None)."""
    if client is None:
        import anthropic  # optional dependency

        client = anthropic.AsyncAnthropic()

    t = Transcript(question=question, role=role, model=model)
    server = create_server(role)
    t0 = time.perf_counter()
    async with Client(server) as mcp:
        listed = (await mcp.list_tools()).tools
        tools = [{"name": x.name, "description": x.description or "", "input_schema": x.input_schema} for x in listed]
        system = f"{SYSTEM}\n\nThe user's role: {role}. {mcp.instructions or ''}"
        messages: list[dict] = [{"role": "user", "content": question}]

        for _ in range(MAX_TURNS):
            t.turns += 1
            resp = await client.messages.create(
                model=model, max_tokens=1200, system=system, tools=tools, messages=messages,
            )
            t.input_tokens += resp.usage.input_tokens
            t.output_tokens += resp.usage.output_tokens
            messages.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]})

            if resp.stop_reason != "tool_use":
                t.answer = "".join(b.text for b in resp.content if b.type == "text").strip()
                break

            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                r = await mcp.call_tool(block.name, block.input)
                text = "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                t.tool_calls.append(ToolCall(block.name, dict(block.input), bool(r.is_error), text))
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text,
                                "is_error": bool(r.is_error)})
            messages.append({"role": "user", "content": results})
        else:
            t.error = f"no answer after {MAX_TURNS} turns"

    t.latency_s = round(time.perf_counter() - t0, 2)
    return t


def format_transcript(t: Transcript) -> str:
    lines = [f"Q ({t.role}): {t.question}"]
    for c in t.tool_calls:
        flag = " [error]" if c.is_error else ""
        lines.append(f"  → {c.name}({json.dumps(c.args)}){flag}")
    lines.append(f"A: {t.answer or t.error}")
    lines.append(f"   {t.turns} turns, {t.input_tokens}+{t.output_tokens} tokens, {t.latency_s}s, {t.model}")
    return "\n".join(lines)
