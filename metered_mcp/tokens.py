"""Mint and verify HMAC-signed bearer tokens.

A tiny stand-in for a real OAuth authorization server, so the project runs with
no external IdP. Token = base64url(claims) + "." + base64url(HMAC-SHA256).
To use a real IdP, replace `verify` with JWT verification against its JWKS.
"""

import base64
import hashlib
import hmac
import json
import time


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())


def mint(secret: str, sub: str, scopes: list[str], aud: str, ttl: int = 3600) -> str:
    claims = {"sub": sub, "scopes": scopes, "aud": aud, "exp": int(time.time()) + ttl}
    body = _b64(json.dumps(claims).encode())
    return f"{body}.{_sign(secret, body)}"


def verify(secret: str, token: str, aud: str) -> dict | None:
    """Return the claims if the token is authentic, unexpired and issued for `aud`, else None."""
    try:
        body, sig = token.split(".")
        if not hmac.compare_digest(sig, _sign(secret, body)):
            return None
        claims = json.loads(_unb64(body))
    except ValueError:  # bad split, bad base64, bad JSON
        return None
    if claims.get("exp", 0) <= time.time() or claims.get("aud") != aud:
        return None
    return claims
