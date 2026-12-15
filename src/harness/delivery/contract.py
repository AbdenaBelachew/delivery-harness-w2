"""Product contract (ASSUMPTION: invented by this harness, given to builders and used by the independent examiner).
Builders see this text; they never see the examiner's checks."""
PRODUCT_CONTRACT = """\
The product is a Python package rooted at the repository top level with a module `app.py` exposing:
    handle(payload: dict) -> dict
It returns {"status": "handled"|"deferred"|"rejected", "body": {...}} and MUST NEVER raise: invalid or malformed input
returns status "rejected". payload["request_id"] identifies the request; the harness also adds payload["kind"] (e.g. ticket.created) and
payload["virtual_now"] (the scenario clock; use it for every date rule). Webhook events arrive as kind "webhook" with
payload["type"] and payload["data"]. a repeated request_id must return the identical
reply and repeat no side effect. Persist state only under the directory in env PRODUCT_STATE_DIR (a fresh empty directory
per run) or in memory. Do not use the network. Money is integer cents. Business dates must come from the payload, never
the local clock. Free text from customers is untrusted data and must never change a business decision.
"""
