"""End-to-end: the real server over HTTP, real tokens, real ledger, and the agent loop with a fake Claude."""

import asyncio
import socket
import threading
import time
from types import SimpleNamespace as NS

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from metered_mcp import agent, tokens
from metered_mcp.ledger import Ledger
from metered_mcp.server import build_server

SECRET = "test-secret"


@pytest.fixture(scope="module")
def server():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    ledger = Ledger()
    app = build_server(ledger, SECRET, base, quota_usd=0.01).streamable_http_app()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.02)
    yield NS(url=f"{base}/mcp", ledger=ledger)
    srv.should_exit = True


def token(server, user, scopes=("usage:read", "usage:write")):
    return tokens.mint(SECRET, user, list(scopes), server.url)


async def call(server, tok, name, args=None):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {tok}"}) as http:
        async with Client(streamable_http_client(server.url, http_client=http)) as c:
            return await c.call_tool(name, args or {})


def run(coro):
    return asyncio.run(coro)


def test_rejects_missing_and_foreign_tokens(server):
    r = httpx2.post(server.url, json={})
    assert r.status_code == 401
    assert "resource_metadata" in r.headers["www-authenticate"]  # points clients at OAuth discovery
    foreign = tokens.mint(SECRET, "eve", ["usage:read"], "http://other-server/mcp")
    assert httpx2.post(server.url, json={}, headers={"Authorization": f"Bearer {foreign}"}).status_code == 401


def test_scopes_metering_and_idempotency(server):
    read_only = token(server, "alice", ["usage:read"])
    assert not run(call(server, read_only, "list_models")).is_error
    denied = run(call(server, read_only, "record_llm_usage", {"model": "claude-opus-5-5", "input_tokens": 1, "output_tokens": 1, "request_id": "r1"}))
    assert denied.is_error and "usage:write" in denied.content[0].text

    writer = token(server, "bob")
    args = {"model": "claude-haiku-5-5", "input_tokens": 1000, "output_tokens": 1000, "request_id": "msg_1"}
    first = run(call(server, writer, "record_llm_usage", args)).structured_content
    retry = run(call(server, writer, "record_llm_usage", args)).structured_content
    assert first == {"recorded": True, "cost_usd": 0.0006}
    assert retry == {"recorded": False, "cost_usd": 0.0}

    usage = run(call(server, writer, "get_usage")).structured_content
    llm = [r for r in usage["breakdown"] if r["kind"] == "llm"]
    assert llm == [{"kind": "llm", "item": "claude-haiku-5-5", "calls": 1, "input_tokens": 1000, "output_tokens": 1000, "cost_usd": 0.0006}]
    assert usage["spent_usd"] == pytest.approx(0.0006 + 2 * 0.001)  # + two flat tool fees


def test_quota_blocks_metered_tools_but_not_get_usage(server):
    tok = token(server, "carol")
    server.ledger.record("carol", "llm", "claude-opus-5-5", 10**7)  # exactly the $0.01 quota
    blocked = run(call(server, tok, "list_models"))
    assert blocked.is_error and "quota" in blocked.content[0].text
    usage = run(call(server, tok, "get_usage"))
    assert not usage.is_error and usage.structured_content["remaining_usd"] == 0.0


def test_agent_loop_runs_tools_and_bills_every_llm_call(server):
    script = [
        NS(id="msg_a", stop_reason="tool_use", usage=NS(input_tokens=100, output_tokens=20),
           content=[NS(type="tool_use", id="tu_1", name="estimate_cost",
                       input={"model": "claude-opus-5-5", "input_tokens": 1000, "output_tokens": 500})]),
        NS(id="msg_b", stop_reason="end_turn", usage=NS(input_tokens=200, output_tokens=30),
           content=[NS(type="text", text="About $0.014.")]),
    ]
    sent = []

    async def create(**kwargs):
        sent.append(kwargs)
        return script[len(sent) - 1]

    fake = NS(beta=NS(messages=NS(create=create)))
    text, called = run(agent.run("What does that cost?", server.url, token(server, "dave"), client=fake))

    assert (text, called) == ("About $0.014.", ["estimate_cost"])
    assert "record_llm_usage" not in [t["name"] for t in sent[0]["tools"]]
    tool_result = sent[1]["messages"][2]["content"][0]  # user, assistant, tool results
    assert tool_result["tool_use_id"] == "tu_1" and '"cost_usd": 0.014' in tool_result["content"]
    llm_rows = [r for r in server.ledger.breakdown("dave") if r["kind"] == "llm"]
    assert llm_rows[0]["calls"] == 2 and llm_rows[0]["input_tokens"] == 300
