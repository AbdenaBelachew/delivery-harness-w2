"""Sim Hours request authentication: Standard Webhooks (official Factory contract v1).

Headers: webhook-id, webhook-timestamp, webhook-signature = "v1,<base64 HMAC-SHA256 of '<id>.<timestamp>.<raw body>'>".
Key: the whsec_... secret (base64 payload after the prefix; a secret without the prefix is used as raw bytes).
Reject a timestamp more than 5 minutes off. Never act twice on the same webhook-id (see SeenIds).
"""
import base64
import hashlib
import hmac
import time

MAX_SKEW_SECONDS = 300


class AuthError(Exception):
    pass


def _key(secret: str) -> bytes:
    if secret.startswith("whsec_"):
        try:
            return base64.b64decode(secret[6:], validate=True)
        except ValueError:
            raise AuthError("malformed secret")
    return secret.encode()


def sign(secret: str, webhook_id: str, timestamp: int, raw_body: bytes) -> str:
    mac = hmac.new(_key(secret), f"{webhook_id}.{timestamp}.".encode() + raw_body, hashlib.sha256).digest()
    return "v1," + base64.b64encode(mac).decode()


def verify(secret: str, webhook_id: str, timestamp: str, signature: str, raw_body: bytes, now: float | None = None) -> None:
    if not secret:
        raise AuthError("server secret not configured")
    if not webhook_id or not timestamp or not signature:
        raise AuthError("missing webhook headers")
    try:
        ts = int(timestamp)
    except ValueError:
        raise AuthError("malformed timestamp")
    if abs((now if now is not None else time.time()) - ts) > MAX_SKEW_SECONDS:
        raise AuthError("stale timestamp")
    expected = sign(secret, webhook_id, ts, raw_body)
    # the header may carry several space-separated signatures (key rotation)
    exp = expected.encode()
    # compare as bytes: compare_digest raises TypeError (-> HTTP 500) on a non-ASCII str, which an attacker controls
    if not any(hmac.compare_digest(exp, c.encode("utf-8", "replace")) for c in signature.split()):
        raise AuthError("bad signature")
