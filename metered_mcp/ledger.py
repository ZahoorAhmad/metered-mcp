"""Usage ledger: prices, per-user spend, quotas. SQLite, integer nano-dollars.

Money is stored as integer nano-USD (1e-9 USD) so sums are exact: no float drift.
"""

import sqlite3
import time

NANO = 1_000_000_000

# nano-USD per token = USD per 1M tokens * 1000. Anthropic list prices, Nov 2026.
PRICES = {
    "claude-opus-5-5": (4_000, 20_000),  # $4 in / $20 out per MTok
    "claude-sonnet-5-5": (2_000, 10_000),  # $2 / $10
    "claude-haiku-5-5": (100, 500),  # $0.10 / $0.50
}

TOOL_CALL_NUSD = 1_000_000  # $0.001 flat fee per metered tool call


def llm_cost(model: str, input_tokens: int, output_tokens: int) -> int:
    price_in, price_out = PRICES[model]
    return input_tokens * price_in + output_tokens * price_out


def usd(nusd: int) -> float:
    return nusd / NANO


class Ledger:
    def __init__(self, path: str = ":memory:"):
        # One connection, used from the server's single event-loop thread.
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS usage (
                id INTEGER PRIMARY KEY,
                ts REAL NOT NULL,
                user TEXT NOT NULL,
                kind TEXT NOT NULL,          -- 'tool' or 'llm'
                item TEXT NOT NULL,          -- tool name or model id
                input_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                cost_nusd INTEGER NOT NULL,
                idempotency_key TEXT UNIQUE  -- e.g. the LLM response id; NULLs never collide
            )"""
        )

    def record(self, user, kind, item, cost_nusd, input_tokens=0, output_tokens=0, key=None) -> bool:
        """Append a usage row. Returns False if `key` was already recorded (retry-safe)."""
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO usage (ts, user, kind, item, input_tokens, output_tokens, cost_nusd, idempotency_key)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (time.time(), user, kind, item, input_tokens, output_tokens, cost_nusd, key),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def spent(self, user: str) -> int:
        row = self.db.execute("SELECT COALESCE(SUM(cost_nusd), 0) FROM usage WHERE user = ?", (user,)).fetchone()
        return row[0]

    def breakdown(self, user: str) -> list[dict]:
        rows = self.db.execute(
            "SELECT kind, item, COUNT(*), SUM(input_tokens), SUM(output_tokens), SUM(cost_nusd)"
            " FROM usage WHERE user = ? GROUP BY kind, item ORDER BY kind, item",
            (user,),
        ).fetchall()
        return [
            {"kind": k, "item": i, "calls": n, "input_tokens": ti, "output_tokens": to, "cost_usd": usd(c)}
            for k, i, n, ti, to, c in rows
        ]
