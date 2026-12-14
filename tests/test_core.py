from metered_mcp import tokens
from metered_mcp.ledger import Ledger, llm_cost, usd

AUD = "http://127.0.0.1:8000/mcp"


def test_token_roundtrip_and_rejections():
    t = tokens.mint("s3cret", "alice", ["usage:read"], AUD)
    assert tokens.verify("s3cret", t, AUD)["sub"] == "alice"
    assert tokens.verify("wrong", t, AUD) is None  # bad signature
    assert tokens.verify("s3cret", t, "http://evil/mcp") is None  # wrong audience
    assert tokens.verify("s3cret", tokens.mint("s3cret", "a", [], AUD, ttl=-1), AUD) is None  # expired
    assert tokens.verify("s3cret", "garbage", AUD) is None
    body, sig = t.split(".")
    assert tokens.verify("s3cret", body[:-2] + "xx." + sig, AUD) is None  # tampered claims


def test_cost_is_exact_integer_math():
    assert llm_cost("claude-opus-5-5", 1_000_000, 1_000_000) == 24 * 10**9  # $4 + $20
    assert usd(llm_cost("claude-haiku-5-5", 3, 7)) == 0.0000038  # 3*0.1 + 7*0.5 micro-dollars


def test_ledger_idempotency_and_sums():
    ledger = Ledger()
    assert ledger.record("alice", "llm", "claude-opus-5-5", 100, key="req_1")
    assert not ledger.record("alice", "llm", "claude-opus-5-5", 100, key="req_1")  # retry not billed
    ledger.record("alice", "tool", "list_models", 5)
    ledger.record("alice", "tool", "list_models", 5)  # no key: always recorded
    ledger.record("bob", "tool", "list_models", 999)
    assert ledger.spent("alice") == 110
    assert {r["item"]: r["calls"] for r in ledger.breakdown("alice")} == {"claude-opus-5-5": 1, "list_models": 2}
