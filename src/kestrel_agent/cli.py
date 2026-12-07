"""kestrel-agent: ask a question, run the evals, or start the MCP server.

    kestrel-agent ask "What drove the 2025 EBITDA miss?" --role group_fpa
    kestrel-agent eval --model claude-sonnet-5-5 --model claude-haiku-5-5
    kestrel-agent serve --role controller_dach          # stdio MCP server
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

from .warehouse import ROLES


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kestrel-agent")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("ask", help="answer one question")
    a.add_argument("question")
    a.add_argument("--role", default="group_fpa", choices=list(ROLES))
    a.add_argument("--model", default=None)

    e = sub.add_parser("eval", help="run the golden question set")
    e.add_argument("--model", action="append", required=True, help="repeat to compare models")
    e.add_argument("--case", action="append", help="run only these case ids")

    s = sub.add_parser("serve", help="run the MCP server on stdio")
    s.add_argument("--role", default=os.environ.get("KESTREL_ROLE", "group_fpa"), choices=list(ROLES))

    args = p.parse_args(argv)
    if args.cmd == "serve":
        from .server import create_server

        create_server(args.role).run("stdio")
    elif args.cmd == "ask":
        from .agent import DEFAULT_MODEL, ask, format_transcript

        t = asyncio.run(ask(args.question, role=args.role, model=args.model or DEFAULT_MODEL))
        print(format_transcript(t))
    elif args.cmd == "eval":
        from .evals import main as run_evals

        run_evals(args.model, args.case)
    return 0


if __name__ == "__main__":
    sys.exit(main())
