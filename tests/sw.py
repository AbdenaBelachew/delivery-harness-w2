"""Test helper: Standard Webhooks headers."""
import itertools
import time

from harness.core.auth import sign

_n = itertools.count(1)


def headers(secret: str, raw: bytes, ts: int | None = None, wid: str | None = None) -> dict:
    ts = int(time.time()) if ts is None else ts
    wid = wid or f"msg_{next(_n)}"
    return {"webhook-id": wid, "webhook-timestamp": str(ts), "webhook-signature": sign(secret, wid, ts, raw)}
