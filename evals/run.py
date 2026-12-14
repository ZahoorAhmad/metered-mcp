"""Tool-routing eval: does Claude call the expected tool for each prompt?

Needs a running server, METERED_MCP_TOKEN, and Anthropic credentials. Costs real money:
roughly 10 cases x 2 requests each.

    python evals/run.py [--url http://127.0.0.1:8000/mcp]
"""

import argparse
import asyncio
import json
import os
import pathlib
import sys

from metered_mcp.agent import run


async def main(url: str, token: str) -> int:
    cases = json.loads((pathlib.Path(__file__).parent / "cases.json").read_text())
    passed = 0
    for case in cases:
        try:
            _, called = await run(case["prompt"], url, token)
            ok = case["expect_tool"] in called
        except Exception as e:  # one broken case must not hide the rest
            called, ok = [f"error: {e}"], False
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['prompt'][:60]:<60}  expected={case['expect_tool']} got={called}")
    print(f"\n{passed}/{len(cases)} passed")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000/mcp")
    token = os.environ.get("METERED_MCP_TOKEN") or sys.exit("set METERED_MCP_TOKEN")
    sys.exit(asyncio.run(main(parser.parse_args().url, token)))
