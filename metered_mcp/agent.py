"""A hand-written agent loop: Claude picks tools, the MCP server runs them, every LLM call is metered.

Written without the SDK's tool runner on purpose, so each step of the loop is visible.
"""

import argparse
import asyncio
import os
import sys

import httpx2
from anthropic import AsyncAnthropic
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

MODEL = "claude-opus-5-5"
MAX_TURNS = 10


async def run(prompt: str, mcp_url: str, token: str, client=None) -> tuple[str, list[str]]:
    """Answer `prompt` using the server's tools. Returns (final text, names of tools Claude called)."""
    client = client or AsyncAnthropic()
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})
    async with http, Client(streamable_http_client(mcp_url, http_client=http)) as mcp:
        listed = await mcp.list_tools()
        # record_llm_usage is the loop's own bookkeeping, not something Claude should call.
        tools = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
            for t in listed.tools
            if t.name != "record_llm_usage"
        ]
        messages = [{"role": "user", "content": prompt}]
        called: list[str] = []

        for _ in range(MAX_TURNS):
            response = await client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                output_config={"effort": "low"},  # simple tool routing; raise for harder tasks
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",  # if a safety classifier declines, the API retries on a fallback model
                tools=tools,
                messages=messages,
            )
            # shortcut: bills every call at MODEL's price even if a fallback model served it; price fallbacks when that matters
            await mcp.call_tool(
                "record_llm_usage",
                {
                    "model": MODEL,
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "request_id": response.id,
                },
            )

            if response.stop_reason == "refusal":
                return "The model declined this request.", called
            if response.stop_reason == "max_tokens":
                raise RuntimeError("response hit max_tokens")
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue
            uses = [b for b in response.content if b.type == "tool_use"]
            if not uses:  # end_turn
                return "".join(b.text for b in response.content if b.type == "text"), called

            results = []
            for use in uses:
                called.append(use.name)
                result = await mcp.call_tool(use.name, use.input)
                text = "\n".join(c.text for c in result.content if c.type == "text")
                results.append(
                    {"type": "tool_result", "tool_use_id": use.id, "content": text or "(empty)", "is_error": result.is_error}
                )
            messages.append({"role": "user", "content": results})  # all results in one message

        raise RuntimeError(f"no final answer after {MAX_TURNS} turns")


def main() -> None:
    parser = argparse.ArgumentParser(prog="metered-agent")
    parser.add_argument("prompt")
    parser.add_argument("--url", default="http://127.0.0.1:8000/mcp")
    args = parser.parse_args()
    token = os.environ.get("METERED_MCP_TOKEN")
    if not token:
        sys.exit("set METERED_MCP_TOKEN (from `metered-mcp token <user>`)")
    text, called = asyncio.run(run(args.prompt, args.url, token))
    print(text)
    print(f"\n[tools called: {', '.join(called) or 'none'}]", file=sys.stderr)


if __name__ == "__main__":
    main()
