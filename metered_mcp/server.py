"""MCP server: OAuth-style bearer auth, per-user metering and quotas on every tool call."""

import argparse
import os
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from metered_mcp import tokens
from metered_mcp.ledger import NANO, PRICES, TOOL_CALL_NUSD, Ledger, llm_cost, usd

READ, WRITE = "usage:read", "usage:write"


def build_server(ledger: Ledger, secret: str, base_url: str, quota_usd: float) -> MCPServer:
    resource = f"{base_url}/mcp"  # the audience every token must be minted for
    quota_nusd = round(quota_usd * NANO)

    class Verifier:
        async def verify_token(self, token: str) -> AccessToken | None:
            claims = tokens.verify(secret, token, resource)
            if claims is None:
                return None
            return AccessToken(
                token=token,
                client_id=claims["sub"],
                subject=claims["sub"],
                scopes=claims["scopes"],
                expires_at=claims["exp"],
                resource=resource,
            )

    mcp = MCPServer(
        "metered-mcp",
        instructions="Tools for looking up Claude model prices and tracking your own metered usage.",
        token_verifier=Verifier(),
        auth=AuthSettings(issuer_url=base_url, resource_server_url=resource, required_scopes=[READ], validate_token_resource=True),
    )

    def caller(scope: str = READ) -> str:
        token = get_access_token()
        if token is None or token.subject is None:
            raise ToolError("unauthenticated")
        if scope not in token.scopes:
            raise ToolError(f"token is missing scope {scope!r}")
        return token.subject

    def charge(tool: str, scope: str = READ) -> str:
        """Authorize, enforce the quota, then bill the flat per-call fee."""
        user = caller(scope)
        if ledger.spent(user) >= quota_nusd:
            raise ToolError(f"quota of ${quota_usd:.2f} exhausted; call get_usage for details")
        ledger.record(user, "tool", tool, TOOL_CALL_NUSD)
        return user

    @mcp.tool()
    def list_models() -> dict[str, Any]:
        """List the Claude models this server prices, with USD per 1M input and output tokens."""
        charge("list_models")
        return {m: {"input_per_mtok": i / 1000, "output_per_mtok": o / 1000} for m, (i, o) in PRICES.items()}

    @mcp.tool()
    def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> dict[str, Any]:
        """Estimate the USD cost of one Claude request with the given token counts."""
        charge("estimate_cost")
        _check_usage(model, input_tokens, output_tokens)
        return {"model": model, "cost_usd": usd(llm_cost(model, input_tokens, output_tokens))}

    @mcp.tool()
    def record_llm_usage(model: str, input_tokens: int, output_tokens: int, request_id: str) -> dict[str, Any]:
        """Bill the caller for one LLM request. Idempotent on request_id: a retry is never billed twice."""
        user = charge("record_llm_usage", WRITE)
        _check_usage(model, input_tokens, output_tokens)
        cost = llm_cost(model, input_tokens, output_tokens)
        recorded = ledger.record(user, "llm", model, cost, input_tokens, output_tokens, key=request_id)
        return {"recorded": recorded, "cost_usd": usd(cost) if recorded else 0.0}

    @mcp.tool()
    def get_usage() -> dict[str, Any]:
        """Show what the caller has spent, their quota and a per-tool / per-model breakdown. Free, so it works after the quota runs out."""
        user = caller()
        spent = ledger.spent(user)
        return {
            "user": user,
            "spent_usd": usd(spent),
            "quota_usd": quota_usd,
            "remaining_usd": usd(max(quota_nusd - spent, 0)),
            "breakdown": ledger.breakdown(user),
        }

    return mcp


def _check_usage(model: str, input_tokens: int, output_tokens: int) -> None:
    if model not in PRICES:
        raise ToolError(f"unknown model {model!r}; known: {', '.join(PRICES)}")
    if input_tokens < 0 or output_tokens < 0:
        raise ToolError("token counts must be >= 0")


def main() -> None:
    parser = argparse.ArgumentParser(prog="metered-mcp")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the MCP server over streamable HTTP")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--db", default="metered.db")
    serve.add_argument("--quota-usd", type=float, default=1.0, help="spend limit per user")
    tok = sub.add_parser("token", help="mint a bearer token for a user")
    tok.add_argument("user")
    tok.add_argument("--scopes", nargs="+", default=[READ, WRITE])
    tok.add_argument("--ttl", type=int, default=3600, help="seconds")
    tok.add_argument("--url", default="http://127.0.0.1:8000", help="server base URL (the token audience)")
    args = parser.parse_args()

    secret = os.environ.get("METERED_MCP_SECRET")
    if not secret:
        parser.error("set METERED_MCP_SECRET (any long random string) first")

    if args.cmd == "token":
        print(tokens.mint(secret, args.user, args.scopes, f"{args.url}/mcp", args.ttl))
        return
    base_url = f"http://{args.host}:{args.port}"
    build_server(Ledger(args.db), secret, base_url, args.quota_usd).run(
        "streamable-http", host=args.host, port=args.port
    )


if __name__ == "__main__":
    main()
