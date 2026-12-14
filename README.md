# metered-mcp

[![tests](https://github.com/ZahoorAhmad/metered-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/ZahoorAhmad/metered-mcp/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.11%2B-blue)
![license](https://img.shields.io/badge/license-MIT-green)

**An MCP server that knows who is calling, what they are allowed to do, and what it costs.**

Most MCP server examples have no auth and no billing. Real products need both. This project is a small, readable reference for the pieces you need before you can charge for an AI feature:

| Piece | What it does here |
|---|---|
| **Auth** | Every request needs a bearer token. Tokens carry a user, scopes and an audience; the server rejects bad signatures, expired tokens, and tokens minted for another server. |
| **Scopes** | `usage:read` to use the tools, `usage:write` to record LLM spend. |
| **Metering** | Every tool call is billed a flat fee. Every LLM call is billed by input and output tokens at the model's price. |
| **Idempotency** | LLM usage is keyed by the response id, so a retried request is never billed twice. |
| **Quotas** | Each user has a spend limit. Once it's reached, metered tools refuse; `get_usage` keeps working so users can see why. |
| **Agent loop** | A hand-written Claude agent loop (no framework) that calls the tools and reports its own token usage back to the server. |
| **Evals** | Ten prompts that check Claude picks the right tool. |

About 350 lines of Python. Two dependencies: the official `mcp` and `anthropic` SDKs.

---

## How it fits together

```mermaid
flowchart LR
    U([You]) -->|prompt| A[Agent loop<br/><code>agent.py</code>]
    A <-->|messages + tool schemas| C[(Claude API)]
    A -->|Bearer token<br/>MCP over HTTP| S[MCP server<br/><code>server.py</code>]
    S --> V{Token valid?<br/>scope ok?<br/>under quota?}
    V -- no --> X[401 / tool error]
    V -- yes --> T[Run tool]
    T --> L[(SQLite ledger<br/><code>ledger.py</code>)]
    A -.->|record_llm_usage<br/>after every Claude call| S
```

## One request, step by step

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant A as Agent loop
    participant C as Claude
    participant S as MCP server
    participant L as Ledger

    U->>A: "What would 20k in / 3k out on Opus cost?"
    A->>S: list_tools (Bearer token)
    S-->>A: list_models, estimate_cost, get_usage
    A->>C: prompt + tool schemas
    C-->>A: tool_use estimate_cost(...)
    A->>S: record_llm_usage(tokens, request_id)
    S->>L: insert llm row (unique request_id)
    A->>S: estimate_cost(...)
    S->>S: check token, scope, quota
    S->>L: insert $0.001 tool fee
    S-->>A: {"cost_usd": 0.14}
    A->>C: tool_result
    C-->>A: final answer
    A->>S: record_llm_usage(tokens, request_id)
    A-->>U: "About $0.14"
```

## What a token is checked for

```mermaid
flowchart TD
    R[Request] --> H{Authorization header?}
    H -- no --> E1[401 + WWW-Authenticate<br/>pointing to OAuth metadata]
    H -- yes --> S{HMAC signature matches?}
    S -- no --> E1
    S -- yes --> X{Expired?}
    X -- yes --> E1
    X -- no --> AU{Audience = this server?}
    AU -- no --> E1
    AU -- yes --> SC{Has required scope?}
    SC -- no --> E2[Tool error: missing scope]
    SC -- yes --> Q{Spent < quota?}
    Q -- no --> E3[Tool error: quota exhausted]
    Q -- yes --> OK[Run tool, bill it]
```

---

## Quick start

```bash
git clone https://github.com/ZahoorAhmad/metered-mcp.git
cd metered-mcp
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'

export METERED_MCP_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(32))")

# 1. start the server (quota: $1 per user)
metered-mcp serve --quota-usd 1.0 &

# 2. mint a token for a user
export METERED_MCP_TOKEN=$(metered-mcp token alice)

# 3. ask the agent something (needs Anthropic credentials, see below)
metered-agent "How much would 20k input and 3k output tokens on Opus 5.5 cost?"
```

The agent prints the answer, then the tools it called. Ask it `"How much have I spent?"` to see your own bill, including the tokens the agent itself used.

**Anthropic credentials:** run `ant auth login`, or set `ANTHROPIC_API_KEY`.

### Use it from Claude Code (or any MCP client)

```bash
claude mcp add --transport http metered http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer $METERED_MCP_TOKEN"
```

### Run the tests

```bash
pytest -q
```

The tests start the real server over HTTP on a random port, use real tokens and a real ledger, and drive the agent loop with a scripted fake Claude. They need no API key and cost nothing.

### Run the evals

```bash
python evals/run.py
```

Calls the real Claude API: about 20 requests, a few cents.

---

## Tools

| Tool | Scope | Billed | What it does |
|---|---|---|---|
| `list_models` | `usage:read` | $0.001 | Prices per 1M input/output tokens for each model |
| `estimate_cost(model, input_tokens, output_tokens)` | `usage:read` | $0.001 | Cost of one request |
| `record_llm_usage(model, input_tokens, output_tokens, request_id)` | `usage:write` | $0.001 + tokens | Bill the caller for an LLM call; idempotent on `request_id` |
| `get_usage()` | `usage:read` | free | Spent, quota, remaining, breakdown by tool and model |

## Project layout

```
metered_mcp/
  tokens.py   mint + verify signed bearer tokens (stdlib only)
  ledger.py   prices, SQLite usage table, exact integer money
  server.py   MCP server: auth, scopes, quota, tools, CLI
  agent.py    the agent loop
tests/        end-to-end tests over real HTTP
evals/        tool-routing eval (10 cases)
docs/         design notes
```

## Design decisions

- **Money is integer nano-dollars.** `$0.10 / 1M tokens` is 100 nano-dollars per token, so every sum is exact. Floats drift; billing can't.
- **Tokens are signed, not stored.** The server needs only the secret to verify them. Swap `tokens.verify` for JWT validation against your identity provider's JWKS, and nothing else changes.
- **Audience is checked twice.** Once in `tokens.verify`, and again by the MCP SDK (`validate_token_resource=True`). A token minted for another server never gets in.
- **The agent bills itself.** After every Claude call the loop sends the token counts back to the server with the response id. The server is the single source of truth for spend.
- **`get_usage` is free.** A user who hit their quota still needs to see why.
- **The loop is hand-written.** The SDK has a tool runner that does this for you; writing it out shows every step: call, run tools, return results, repeat.

More detail in [docs/how-it-works.md](docs/how-it-works.md).

## Limits (on purpose)

- The built-in token issuer is a CLI command, not a full OAuth authorization server (no `/authorize` or login page). The server publishes standard OAuth protected-resource metadata, so plugging in a real IdP only means replacing `tokens.verify`.
- The quota check and the charge are two steps. That's safe with one server process; with several, move the check into one SQL transaction or a database with row locks.
- If Claude's safety fallback hands a request to a different model, the agent still bills it at the requested model's price.

## License

MIT
