"""Sim Hours request authentication (brief section: Authorization bearer + X-SimHours-Signature).

Header format (from master prompt): X-SimHours-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>
ASSUMPTION (UNVERIFIED against official brief): the signed message is "<t>.<raw body>".
Confirm against the official brief before relying on it.
"""
import hashlib
import hmac
import time

MAX_SKEW_SECONDS = 300  # assumption; confirm in brief


class AuthError(Exception):
    pass


def verify(secret: str, authorization: str, signature: str, raw_body: bytes, now: float | None = None) -> None:
    if not secret:
        raise AuthError("server secret not configured")
    if not hmac.compare_digest(authorization or "", f"Bearer {secret}"):
        raise AuthError("bad authorization")
    try:
        parts = dict(p.split("=", 1) for p in (signature or "").split(","))
        ts, v1 = int(parts["t"]), parts["v1"]
    except (KeyError, ValueError):
        raise AuthError("malformed signature header")
    if abs((now if now is not None else time.time()) - ts) > MAX_SKEW_SECONDS:
        raise AuthError("stale timestamp")
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, v1):
        raise AuthError("bad signature")
