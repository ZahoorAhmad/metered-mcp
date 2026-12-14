# How it works

This walks through the code in the order a request touches it.

## 1. Tokens (`metered_mcp/tokens.py`)

A token is two base64url parts joined by a dot:

```
eyJzdWIiOiAiYWxpY2UiLCAic2NvcGVzIjogWyJ1c2FnZTpyZWFkIl0sIC4uLn0 . 3q2-7w...
└───────────────── claims (JSON) ─────────────────────────────┘   └ HMAC-SHA256 ┘
```

The claims are:

| Claim | Example | Meaning |
|---|---|---|
| `sub` | `alice` | who the token is for; this is the billing account |
| `scopes` | `["usage:read", "usage:write"]` | what they may do |
| `aud` | `http://127.0.0.1:8000/mcp` | which server the token is for |
| `exp` | `1765900000` | Unix time it stops working |

`verify` returns `None` (and the request gets `401`) if any of these fail: the signature (compared in constant time), the expiry, or the audience. The audience check stops a token minted for server A from being replayed against server B. This is the same job the `aud` claim does in a JWT, and what RFC 8707 resource indicators are for.

**To use a real identity provider**, make `verify` decode a JWT with your IdP's public keys (JWKS) and return the same claims. Nothing else changes.

## 2. The server (`metered_mcp/server.py`)

`build_server` wires three things into the MCP SDK's `MCPServer`:

1. A **token verifier**. The SDK calls it for every HTTP request. It turns a valid token into an `AccessToken`.
2. **Auth settings**. These tell the SDK to require `usage:read` on every request, refuse tokens for another resource, and publish OAuth discovery metadata at `/.well-known/oauth-protected-resource/mcp`, which MCP clients read to find out how to authenticate.
3. **Tools**. Each tool starts with `charge(tool_name, scope)`, which:
   - reads the current user from the request's access token
   - checks the tool's scope
   - refuses if the user has already spent their quota
   - records the flat $0.001 tool fee

Errors are raised as `ToolError`, so the client (and Claude) sees the reason, for example `quota of $1.00 exhausted`. Any other exception would show only as "Error executing tool".

## 3. The ledger (`metered_mcp/ledger.py`)

One table, append-only:

```mermaid
erDiagram
    usage {
        int id PK
        real ts "unix time"
        text user "token sub"
        text kind "tool | llm"
        text item "tool name or model id"
        int input_tokens
        int output_tokens
        int cost_nusd "nano-USD, exact"
        text idempotency_key UK "LLM response id; NULL for tool fees"
    }
```

- **Spend** is `SUM(cost_nusd)` for the user. Nothing is cached, so the number can't drift from the rows.
- **Idempotency**: `record_llm_usage` passes the Claude response id as `idempotency_key`. The column is `UNIQUE`, so recording the same response twice fails the insert, and the tool returns `{"recorded": false}`. Network retries are safe.
- **Prices** are integers in nano-USD per token: `USD per 1M tokens × 1000`.

| Model | Input $/MTok | Output $/MTok | nano-USD/token in, out |
|---|---|---|---|
| `claude-opus-5-5` | 4.00 | 20.00 | 4000, 20000 |
| `claude-sonnet-5-5` | 2.00 | 10.00 | 2000, 10000 |
| `claude-haiku-5-5` | 0.10 | 0.50 | 100, 500 |

## 4. The agent loop (`metered_mcp/agent.py`)

```mermaid
stateDiagram-v2
    [*] --> ListTools: connect with Bearer token
    ListTools --> AskClaude: tool schemas (minus record_llm_usage)
    AskClaude --> Bill: response
    Bill --> CheckStop: record_llm_usage(tokens, response.id)
    CheckStop --> [*]: end_turn → return text
    CheckStop --> [*]: refusal → return notice
    CheckStop --> AskClaude: pause_turn → continue
    CheckStop --> RunTools: tool_use
    RunTools --> AskClaude: all tool_results in one user message
    AskClaude --> [*]: 10 turns without an answer → error
```

Points worth noticing:

- The MCP tool list goes straight to Claude: an MCP tool's `input_schema` is already the JSON Schema the Claude API expects.
- `record_llm_usage` is hidden from Claude. Billing is the loop's job, not the model's.
- Every Claude response is billed **before** its tools run, so a crash halfway through still leaves the tokens on the bill.
- All tool results from one turn go back in **one** user message, with `is_error` set when a tool failed, so Claude can recover (for example, when the quota is reached).
- The request sets `fallbacks: "default"`: if a safety classifier declines, the API retries on a fallback model in the same call.
- Model: `claude-opus-5-5` at `effort: "low"`. Tool routing like this is simple work; raise the effort for harder tasks.

## 5. Tests and evals

| | What | Costs money? |
|---|---|---|
| `tests/test_core.py` | token forgery, expiry, wrong audience, exact money math, idempotency | no |
| `tests/test_server.py` | real HTTP server: 401s, scopes, quota, billing, and the agent loop with a scripted fake Claude | no |
| `evals/run.py` | 10 real prompts: does Claude call the expected tool? | yes, a few cents |

## Going to production

| Change | Why |
|---|---|
| JWT verification against your IdP in `tokens.verify` | real users, real login |
| Postgres instead of SQLite, quota check + insert in one transaction | several server processes |
| Price the fallback model if the agent's request is served by one | exact bills when fallbacks happen |
| Per-user quotas from your plans table | different plans get different limits |
