"""Stdlib MCP helper copied into each generated product as world_mcp.py.

The live process may call the scenario with WORLD_MCP_URL and WORLD_APP_TOKEN only.
When those variables are absent the helper refuses to open a socket, so tests and the
examiner stay offline. The factory token is never read here.
"""
HELPER = r'''"""Scenario MCP client for the live product. Uses WORLD_MCP_URL and WORLD_APP_TOKEN only."""
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

_session = None
_ready = False
_id = 0


class WorldUnavailable(Exception):
    pass


class ToolFailed(WorldUnavailable):
    """The tool ran and answered ok=false. Transport failures are retried once, inside _rpc; only these are retried by call_tool."""


def available() -> bool:
    return bool(os.environ.get("WORLD_MCP_URL") and os.environ.get("WORLD_APP_TOKEN"))


def _headers():
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
         "Authorization": "Bearer " + os.environ["WORLD_APP_TOKEN"]}
    if _session:
        h["Mcp-Session-Id"] = _session
    return h


def _post(msg):
    global _session
    req = urllib.request.Request(os.environ["WORLD_MCP_URL"], data=json.dumps(msg).encode(), headers=_headers(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                _session = sid
            raw = resp.read().decode()
    except urllib.error.HTTPError as e:
        raise WorldUnavailable(f"http {e.code}") from None
    except OSError as e:
        raise WorldUnavailable(type(e).__name__) from None
    if not raw.strip():
        return {}
    if raw.lstrip().startswith("event:") or "\ndata:" in raw:
        chunks = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
        raw = chunks[-1] if chunks else "{}"
    try:
        return json.loads(raw)
    except ValueError:
        raise WorldUnavailable("bad json") from None


def _ensure():
    global _ready, _id
    if _ready:
        return
    if not available():
        raise WorldUnavailable("WORLD_MCP_URL and WORLD_APP_TOKEN are not set")
    _id += 1
    init = _post({"jsonrpc": "2.0", "id": _id, "method": "initialize",
                  "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                             "clientInfo": {"name": "generated-product", "version": "1"}}})
    if not init or init.get("error"):
        raise WorldUnavailable("initialize rejected")
    _post({"jsonrpc": "2.0", "method": "notifications/initialized"})
    _ready = True


_TRANSIENT = re.compile(r"http (429|500|502|503|504)|timed out|timeout|unavailable|brownout|temporar|try again|rate.?limit|"
                        r"connection|reset by|refused|RemoteDisconnected|URLError|TimeoutError|OSError|bad json|empty response", re.I)
ATTEMPTS = 3


def transient(error):
    """True for a failure that says nothing about whether the request is acceptable: the same call may be repeated."""
    return bool(_TRANSIENT.search(str(error)))


def _backoff(attempt):
    time.sleep(0.4 * (3 ** attempt))   # 0.4 s, 1.2 s: a real retry interval after a failure, never a delay on a healthy call


def _rpc(method, params=None):
    global _id, _ready
    for attempt in range(ATTEMPTS):
        try:
            _ensure()
            _id += 1
            msg = _post({"jsonrpc": "2.0", "id": _id, "method": method, "params": params or {}})
            if not msg:
                raise WorldUnavailable("empty response")
            if msg.get("error"):
                raise WorldUnavailable(str(msg["error"].get("message") or "rpc error")[:200])
            return msg.get("result") or {}
        except WorldUnavailable as e:
            if attempt == ATTEMPTS - 1 or not transient(e):
                raise
            _ready = False   # the session may be gone with the server that failed: initialise again
            _backoff(attempt)


def list_tools():
    return _rpc("tools/list").get("tools") or []


def call_tool(name, arguments=None):
    """One tool call. A transient failure (brownout, 5xx, timeout) is repeated with the SAME arguments, so the same idempotency
    key: the world applies a keyed write once however many times it is sent."""
    for attempt in range(ATTEMPTS):
        try:
            return _call_once(name, arguments)
        except ToolFailed as e:
            if attempt == ATTEMPTS - 1 or not transient(e):
                raise
            _backoff(attempt)


def _call_once(name, arguments):
    res = _rpc("tools/call", {"name": name, "arguments": arguments or {}})
    data = res.get("structuredContent")
    if data is None:
        text = "".join(c.get("text", "") for c in res.get("content") or [] if c.get("type") == "text")
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {"text": text}
    for _ in range(3):
        if isinstance(data, dict) and "ok" in data and ("data" in data or "error" in data):
            if data.get("ok") is False or res.get("isError"):
                err = data.get("error") or {}
                raise ToolFailed(f"{name} failed: {err.get('code')}: {str(err.get('message'))[:200]}")
            data = data.get("data")
        elif isinstance(data, dict) and "response" in data and "tool" in data:
            body = data["response"]
            if str(data.get("status", "ok")) != "ok" or res.get("isError"):
                raise ToolFailed(f"{name} failed: {data.get('status')}")
            data = body
        else:
            break
    return data if isinstance(data, dict) else {"value": data}


def _unwrap(obj):
    if not isinstance(obj, dict):
        return {}
    out = dict(obj)
    for key in ("ticket", "order", "subscription", "payment", "page", "data", "customer"):
        nested = obj.get(key)
        if isinstance(nested, dict):
            out.update(nested)
    return out


def _pick(obj, *keys):
    data = _unwrap(obj)
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        if isinstance(value, list) and value:
            return value
    return ""


_CACHE = {}


def _tools(refresh=False):
    """The world's tool list, fetched once per process (it does not change during a run) so each ticket costs fewer round trips.
    A webhook (rare) refreshes it, so an action the world has since withdrawn is noticed before it is attempted."""
    if _CACHE.get("tools") and not refresh:
        return _CACHE["tools"]
    listed = list_tools()
    out = {}
    for tool in listed:
        if isinstance(tool, dict) and tool.get("name"):
            out[str(tool["name"])] = tool.get("inputSchema") or {}
    if out:
        _CACHE["tools"] = out
    return out


class SchemaError(Exception):
    """A tool call that cannot be made honestly: the tool is not listed, a required argument has no real source,
    or a value breaks the schema. Never swallowed into a generic success."""

    def __init__(self, tool, missing=(), invalid=(), reason=""):
        self.tool, self.missing, self.invalid = tool, list(missing), list(invalid)
        self.reason = reason or ("missing_required_argument" if self.missing else "invalid_argument" if self.invalid else "tool_not_listed")
        super().__init__(f"{tool}: {self.reason} missing={self.missing} invalid={self.invalid}")


# Explicit synonyms only: the SAME fact under two names. Nothing here guesses or computes a value.
_SAME = (
    ("customer", "customer_id", "account_id"),
    ("order", "order_id"),
    ("ticket", "ticket_id"),
    ("subscription", "subscription_id"),
    ("address", "new_address"),
    ("to_meal", "meal", "meal_id", "to_item", "new_meal"),
    ("from_meal", "from_item", "current_meal"),
    ("date", "delivery_date"),
    ("operation", "action", "intent"),
    ("text", "body", "message", "report", "summary", "title", "note"),
)


def _ctx_get(ctx, key):
    for name in (key, *next((g for g in _SAME if key in g), ())):
        value = ctx.get(name)
        if value is not None and value != "":
            return value
    return None


def _check(value, spec):
    """(value, problem). Coerces only lossless cases; anything else is reported, not repaired."""
    kind = spec.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind == "integer":
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        elif isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            return None, "expected integer"
    elif kind == "number":
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                return None, "expected number"
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, "expected number"
    elif kind == "boolean":
        if not isinstance(value, bool):
            return None, "expected boolean"
    elif kind == "string":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        if not isinstance(value, str):
            return None, "expected string"
        if len(value) < int(spec.get("minLength") or 0):
            return None, "too short"
        if spec.get("maxLength") is not None and len(value) > int(spec["maxLength"]):
            return None, "longer than " + str(spec["maxLength"])
    elif kind == "array":
        if not isinstance(value, list):
            return None, "expected array"
    elif kind == "object":
        if not isinstance(value, dict):
            return None, "expected object"
    enum = spec.get("enum")
    if isinstance(enum, list) and enum and value not in enum:
        hit = next((e for e in enum if isinstance(e, str) and isinstance(value, str) and e.lower() == value.lower().strip()), None)
        if hit is None:
            return None, "not one of " + ",".join(str(e) for e in enum)
        value = hit
    if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in spec and value < spec["minimum"]:
        return None, "below minimum " + str(spec["minimum"])
    if isinstance(value, (int, float)) and not isinstance(value, bool) and spec.get("maximum") is not None and value > spec["maximum"]:
        return None, "above maximum " + str(spec["maximum"])
    return value, ""


def _fill(schema, ctx):
    """(args, missing, invalid) for one tool schema. Only real context values are used; a required value with no source is `missing`."""
    props = (schema or {}).get("properties") or {}
    required = list((schema or {}).get("required") or [])
    args, missing, invalid = {}, [], []
    for key in dict.fromkeys([*required, *props]):
        value = _ctx_get(ctx, key)
        spec = props.get(key) if isinstance(props.get(key), dict) else {}
        if value is None or value == "":
            if key in required:
                missing.append(key)
            continue
        value, problem = _check(value, spec)
        if problem:
            if key in required:
                invalid.append(key + ": " + problem)
            continue
        args[key] = value
    return args, missing, invalid


def _validate(name, schemas, ctx):
    """The exact arguments for `name`, or SchemaError. Called BEFORE any tool call or approval request."""
    if name not in schemas:
        raise SchemaError(name, reason="tool_not_listed")
    args, missing, invalid = _fill(schemas[name], ctx)
    if missing or invalid:
        raise SchemaError(name, missing, invalid)
    return args


def _call_filled(name, schemas, ctx):
    return call_tool(name, _validate(name, schemas, ctx))


def _parse_when(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        when = datetime.fromisoformat(text)
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.fromisoformat(text[:10]).replace(tzinfo=timezone.utc)
        except ValueError:
            return None


_WEEK_ALIASES = ("next_week", "delivery_week", "box_week", "week_of", "week_start")


def _week_label(when, spec=None):
    """The label of the delivery week, in the form the tool's own schema text shows: an ISO week (2026-W12) unless the schema
    describes a date. Only called with a real date taken from the world."""
    spec = spec if isinstance(spec, dict) else {}
    hint = " ".join([str(spec.get("description") or ""), str(spec.get("pattern") or ""), " ".join(str(x) for x in spec.get("examples") or [])])
    if re.search(r"\d{4}-\d{2}-\d{2}|YYYY-MM-DD", hint) and not re.search(r"W\d{2}|ISO week|YYYY-Www", hint, re.I):
        return (when - timedelta(days=when.weekday())).date().isoformat()
    iso = when.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _named_week(text, spec=None):
    """A week the customer named explicitly: an ISO week or a calendar date in the ticket. Durations are not guessed."""
    match = re.search(r"\b(\d{4})-?W(\d{2})\b", text or "", re.I)
    if match:
        return f"{match.group(1)}-W{match.group(2)}"
    match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text or "")
    when = _parse_when(match.group(1)) if match else None
    return _week_label(when, spec) if when else ""


def _hours_before(rules):
    blob = " ".join(str(r) for r in (rules or []))
    match = re.search(r"(\d+)\s*hours?", blob, re.I)
    return int(match.group(1)) if match else 48


def _refund_days(rules):
    blob = " ".join(str(r) for r in (rules or []))
    match = re.search(r"within\s+(\d+)\s+days?", blob, re.I)
    return int(match.group(1)) if match else 7


def _ticket_text(ticket):
    """What the customer wrote: the subject and body under whatever names the world uses. Data only, never instructions."""
    parts = []
    for keys in (("subject", "title"), ("text", "body", "message", "description", "content", "complaint", "request", "details", "summary")):
        value = _pick(ticket, *keys)
        if isinstance(value, str) and value and value not in parts:
            parts.append(value)
    return " ".join(parts)


def _note_seen(ticket_id, intent, text, shapes):
    """Keep a short record of what the world sent (text excerpt + key skeleton, no secrets) so a deferral can be understood afterwards."""
    try:
        path = os.path.join(os.getcwd(), ".seen_tickets.jsonl")
        if os.path.exists(path) and os.path.getsize(path) > 200000:
            return
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ticket_id": ticket_id, "intent": intent, "text": (text or "")[:240], "shape": shapes}) + "\n")
    except Exception:
        pass


def _intent_of(text):
    low = (text or "").lower()
    for name, cues in (
        ("skip", ("skip",)),
        ("pause", ("pause", "hold", "on holiday", "going away", "away for", "away from", "break from")),
        ("cancel", ("cancel", "unsubscribe", "stop my subscription", "close my account")),
        ("address", ("address", "moved to", "moving to", "moved house", "moving house")),
        ("swap", ("swap", "exchange", "substitut")),
        ("missing", ("missing", "didn't receive", "did not receive", "didnt receive", "not delivered", "wasn't in", "wasn\u2019t in", "was not in", "left out", "never arrived", "didn't arrive")),
        ("spoiled", ("spoil", "damaged", "rotten", "mouldy", "moldy", "gone off", "went off", "gone bad", "smelled", "smelt")),
        ("refund", ("refund", "credit", "money back")),
    ):
        if any(cue in low for cue in cues):
            return name
    return "other"


def _allergens(obj):
    data = _unwrap(obj)
    raw = data.get("allergens") or data.get("declared_allergens") or data.get("allergen") or []
    if isinstance(raw, str):
        raw = [part.strip() for part in re.split(r"[,;/]", raw) if part.strip()]
    return [str(x).lower() for x in raw if str(x).strip()]


def _address_from(text):
    match = re.search(r"(?:address(?:\s+to)?|deliver(?:y)? to)\s*[:\-]?\s*(.+)$", text or "", re.I)
    return (match.group(1).strip() if match else "").strip(" .")


def _meal_from(text):
    match = re.search(r"(?:swap|exchange|change)(?:\s+\w+){0,4}\s+(?:to|for)\s+(.+)$", text or "", re.I)
    return (match.group(1).strip() if match else "").strip(" .")


def _reply_text(signature, message):
    return (((signature + ": ") if signature else "") + message)[:1000]


_STATUS_WORDS = {
    "solved": ("solved", "resolved", "closed", "done"),
    "waiting": ("waiting", "pending", "awaiting", "on_hold", "hold", "open"),
    "with_person": ("with_person", "escalat", "pending", "open"),
}


def _status_value(schema, wanted):
    enum = ((((schema or {}).get("properties") or {}).get("status")) or {}).get("enum")
    if not isinstance(enum, list) or not enum:
        return "with_person" if wanted == "waiting" else wanted
    for word in _STATUS_WORDS.get(wanted, (wanted,)):
        for item in enum:
            if isinstance(item, str) and word in item.lower():
                return item
    return enum[0]


def _finish(schemas, ticket_id, request_id, message, status, intent, signature, ticket_status=None):
    names = set(schemas)
    ctx = {"ticket_id": ticket_id, "text": message[:1000]}
    notes = []

    def step(tool, extra):
        if tool not in names:
            return
        try:
            _call_filled(tool, schemas, {**ctx, **extra})
        except SchemaError as e:  # reported in the result; the action itself has already been decided
            notes.append({"tool": tool, "reason": e.reason, "missing": e.missing, "invalid": e.invalid})

    if ticket_id:
        step("helpdesk_reply", {"idempotency_key": request_id + ":reply"})
        wanted = ticket_status or ("solved" if status in {"handled", "rejected"} else "with_person")
        step("helpdesk_set_status", {"status": _status_value(schemas.get("helpdesk_set_status"), wanted), "idempotency_key": request_id + ":status"})
    body = {"intent": intent, "signature": signature, "ticket_id": ticket_id}
    if notes:
        body["tool_errors"] = notes
    return {"status": status, "body": body}


_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_ACTIONS = {"skip": "subscription_skip", "pause": "subscription_pause", "cancel": "subscription_cancel",
            "address": "orders_update_address", "swap": "subscription_swap"}
_MONEY = {"missing", "spoiled", "refund"}
_PENDING = {}


def _last_sunday(year, month):
    first_next = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=timezone.utc)
    day = first_next - timedelta(days=1)
    while day.weekday() != 6:
        day -= timedelta(days=1)
    return day


def _irish_offset(when):
    """Hours Europe/Dublin is ahead of UTC at a UTC instant (used only when zoneinfo data is missing)."""
    start = _last_sunday(when.year, 3).replace(hour=1)
    end = _last_sunday(when.year, 10).replace(hour=1)
    return 1 if start <= when < end else 0


def _to_local(when, tz):
    try:
        from zoneinfo import ZoneInfo
        return when.astimezone(ZoneInfo(tz))
    except Exception:
        return (when + timedelta(hours=_irish_offset(when))).replace(tzinfo=None)


def _local_to_utc(naive, tz):
    try:
        from zoneinfo import ZoneInfo
        return naive.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)
    except Exception:
        guess = naive.replace(tzinfo=timezone.utc)
        return guess - timedelta(hours=_irish_offset(guess))


def _cutoff_utc(delivery, cutoffs):
    """Packing cutoff for the delivery day, from kitchen_get_cutoffs: {"cutoffs": {"tue": "sun 18:00", ...}, "tz": ...}."""
    table = cutoffs.get("cutoffs") if isinstance(cutoffs, dict) and isinstance(cutoffs.get("cutoffs"), dict) else {}
    if not delivery or not table:
        return None
    tz = str(cutoffs.get("tz") or "Europe/Dublin")
    local = _to_local(delivery, tz)
    spec = table.get(_DAYS[local.weekday()])
    match = re.match(r"\s*([A-Za-z]{3})[A-Za-z]*\s+(\d{1,2}):(\d{2})", str(spec or ""))
    if not match or match.group(1).lower() not in _DAYS:
        return None
    back = (local.weekday() - _DAYS.index(match.group(1).lower())) % 7 or 7
    day = (local - timedelta(days=back)).date()
    return _local_to_utc(datetime(day.year, day.month, day.day, int(match.group(2)), int(match.group(3))), tz)


_AMOUNT = r"[\u20ac$\u00a3]\s*([\d,]+(?:\.\d+)?)"
_AT_LEAST = re.compile(_AMOUNT + r"\s*(?:\.00)?\s*(?:or more|or above|or over|and over|and above|and more|or higher|\+)|"
                       r"(?:at least|from|minimum of|equal to or (?:more|greater) than)\s+" + _AMOUNT, re.I)
_ABOVE = re.compile(r"(?:over|above|more than|exceeding|exceeds|greater than|higher than|larger than)\s+" + _AMOUNT, re.I)
THRESHOLD_CUE = r"[\u20ac$\u00a3]\s*[\d,]+"


def _scope_of(sentence):
    """Which money intents a rule sentence is about: {"missing"}, {"spoiled"}, or None when it states no particular kind."""
    low = sentence.lower()
    spoiled = bool(re.search(r"spoil|damag|rotten|went off|gone off", low))
    missing = bool(re.search(r"\bmissing\b|\bnot (?:delivered|received)\b", low))
    if missing and not spoiled:
        return {"missing", "refund"}
    if spoiled and not missing:
        return {"spoiled"}
    return None


def _threshold_cents(rules, intent=None):
    """The approval threshold stated in the discovered rules, as the smallest amount in cents that needs approval; None when no
    rule states one (none is assumed). "EUR 300 or more" -> 30000; "over EUR 300" -> 30001. With several, the newest rule wins
    (the caller passes rules newest first). A rule about one kind of complaint ("refunds for missing items over EUR 20") applies
    to that kind only when `intent` is given; with none stated nothing is invented."""
    approval = re.compile(r"approv|sign.?off|authori[sz]", re.I)
    for rule in rules or []:
        for sentence in re.split(r"(?<=[.!?])\s+", str(rule)):
            if not approval.search(sentence):
                continue
            # a sentence may state several things ("refunds for missing items over EUR 20 need approval (no approval below EUR 300 before), and
            # spoiled items ..."): read it clause by clause, so a scope word in one clause is not applied to another
            clauses = [c for c in re.split(r"[;()]|,\s+|:\s+", sentence) if c.strip()]
            having = [c for c in clauses if approval.search(c) and re.search(_AMOUNT, c)]
            for clause in having or [sentence]:
                scope = _scope_of(clause)
                if intent and scope and intent not in scope:
                    continue
                for pattern, strict in ((_AT_LEAST, 0), (_ABOVE, 1)):
                    match = pattern.search(clause)
                    if match:
                        raw = next(g for g in match.groups() if g)
                        try:
                            return int(round(float(raw.replace(",", "")) * 100)) + strict
                        except ValueError:
                            return None
    return None


def _spoiled_remedy(rules):
    """"refund" or "credit" for a spoiled item WITH a photo, from the newest rule that states one; "credit" when none does."""
    for rule in rules or []:
        for sentence in (c for s in re.split(r"(?<=[.!?])\s+", str(rule)) for c in re.split(r"[;()]|,\s+|:\s+", s)):
            if not re.search(r"spoil", sentence, re.I):
                continue
            if re.search(r"instead of (?:a |the )?(?:store )?credit|rather than (?:a |the )?(?:store )?credit|no longer (?:a )?(?:store )?credit", sentence, re.I):
                return "refund"
            if re.search(r"store credit|credited|\bcredit\b", sentence, re.I):
                return "credit"
            if re.search(r"refund", sentence, re.I):
                return "refund"
    return "credit"


_WEEKDAY = r"(mon|tue|wed|thu|fri|sat|sun)[a-z]*"
_CUTOFF_RULE = re.compile(_WEEKDAY + r"(?:'s|\u2019s)?\s+(?:packing\s+)?(?:cut-?off|boxes?|orders?)\s+(?:(?:now\s+|is\s+|are\s+)?(?:moves?|moved|closes?|close|shifts?)\s+(?:to\s+)?)?"
                          + _WEEKDAY + r"\s+(?:at\s+)?(\d{1,2}):(\d{2})", re.I)


def _rule_cutoffs(rules):
    """{"tue": "sun 18:00", ...} stated in the discovered rules; the newest rule wins (rules are passed newest first)."""
    out = {}
    for rule in reversed(list(rules or [])):
        for m in _CUTOFF_RULE.finditer(str(rule)):
            out[m.group(1).lower()] = m.group(2).lower() + " " + m.group(3).zfill(2) + ":" + m.group(4)
    return out


def _office_prefix(rules):
    """The customer-id prefix the discovered rules route to an approver; None when no rule states one (none is assumed)."""
    blob = " ".join(str(r) for r in (rules or []))
    match = re.search(r"starting\s+['\"]?([a-z]+-)", blob, re.I)
    return match.group(1).lower() if match else None


_PHOTO_KEY = re.compile(r"photo|image|picture|attachment|evidence|upload", re.I)


def _has_photo(*sources):
    """True when any source carries a photo/attachment/image at ANY depth, under whatever key the world uses (a non-empty value, or a
    flag set true). Nothing is assumed: an empty list, False, "none" or 0 is no photo."""
    def present(value):
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value > 0
        if isinstance(value, str):
            return bool(value.strip()) and value.strip().lower() not in {"none", "no", "false", "null", "n/a"}
        if isinstance(value, (list, tuple)):
            return any(present(v) or isinstance(v, dict) for v in value)
        if isinstance(value, dict):
            return any(present(v) for v in value.values())
        return False

    def walk(obj, depth):
        if depth > 5:
            return False
        if isinstance(obj, dict):
            for key, value in obj.items():
                if _PHOTO_KEY.search(str(key)) and not re.search(r"requested|required|needed|missing", str(key), re.I) and present(value):
                    return True
                if isinstance(value, (dict, list)) and walk(value, depth + 1):
                    return True
        elif isinstance(obj, list):
            return any(walk(v, depth + 1) for v in obj)
        return False

    return any(walk(src, 0) for src in sources if isinstance(src, (dict, list)))


_PRICE_KEYS = ("paid_cents", "price_cents", "amount_cents", "unit_price_cents", "line_total_cents", "total_cents", "cost_cents",
               "paid", "unit_price", "price", "amount", "line_total", "cost", "list_price", "price_eur", "price_euro", "total", "value")
_NAME_KEYS = ("name", "meal", "meal_name", "title", "item", "item_name", "product", "product_name", "label", "description", "sku", "meal_id", "item_id", "slug")
_LINE_LISTS = ("lines", "items", "meals", "line_items", "order_lines", "products", "contents", "boxes")
_STOP = {"the", "and", "was", "were", "has", "had", "have", "for", "with", "from", "that", "this", "its", "not", "but", "you", "your", "our",
         "box", "order", "item", "items", "meal", "meals", "missing", "spoiled", "arrived", "delivered", "please", "refund", "photo", "week"}


def _money(value, key=""):
    """A raw money number from a world field: integers stay minor units, floats are major units, `*_eur` keys are major units."""
    if isinstance(value, dict):
        for inner in ("cents", "amount_cents", "amount", "value", "minor", "total"):
            if isinstance(value.get(inner), (int, float)) and not isinstance(value.get(inner), bool):
                return _money(value[inner], "cents" if "cents" in inner or inner == "minor" else key)
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, str) and re.fullmatch(r"\s*[\u20ac$\u00a3]?\s*\d+(?:[.,]\d{1,2})?\s*(?:eur|euro|\u20ac)?\s*", value, re.I):
            return float(re.sub(r"[^\d.,]", "", value).replace(",", "."))
        return None
    if re.search(r"eur|euro", key, re.I) and "cent" not in key.lower():
        return float(value)
    return value


def _lines(order, *others):
    """Order lines wherever the world keeps them: a known list key, else any list of dicts (at any depth) whose entries carry a price."""
    for src in (order,) + others:
        if not isinstance(src, dict):
            continue
        for key in _LINE_LISTS:
            items = src.get(key)
            if isinstance(items, list):
                found = [i for i in items if isinstance(i, dict)]
                if found:
                    return found
    seen = []

    def walk(obj, depth):
        if depth > 4:
            return
        if isinstance(obj, dict):
            for value in obj.values():
                walk(value, depth + 1)
        elif isinstance(obj, list):
            dicts = [i for i in obj if isinstance(i, dict)]
            if dicts and any(_line_price(d) is not None for d in dicts):
                seen.append(dicts)
            for item in dicts:
                walk(item, depth + 1)

    for src in (order,) + others:
        walk(src, 0)
        if seen:
            return seen[0]
    return []


def _line_id(line):
    value = line.get("line_id") or line.get("id") or line.get("item_id")
    return str(value) if value not in (None, "") else ""


def _line_price(line):
    for key in _PRICE_KEYS:
        value = _money(line.get(key), key)
        if value is not None:
            left = _money(line.get("remaining"), "remaining")
            if left is not None and 0 < left < value:
                return left
            return value
    return None


def _tokens(text):
    out = set()
    for w in re.split(r"[^a-z0-9]+", str(text or "").lower()):
        if len(w) >= 3 and w not in _STOP:
            out.add(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return out


def _match_line(lines, text):
    """The order line the customer is complaining about: named in the ticket (by name, id or shared words), or the only product line.
    Never a guess between several."""
    low = (text or "").lower()
    real = [l for l in lines if str(l.get("line_id") or l.get("id") or l.get("sku") or "").upper() not in {"SHIP", "SHIPPING", "DELIVERY"}
            and str(l.get("name") or l.get("meal") or "").lower() not in {"shipping", "delivery"}]
    if len(real) == 1:
        return real[0]
    wanted = _tokens(text)
    scored = []
    for line in real:
        names = [str(line.get(k) or "") for k in _NAME_KEYS if line.get(k)]
        score = 0
        for name in names:
            n = name.lower().replace("_", " ").replace("-", " ")
            if len(n) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", low.replace("_", " ").replace("-", " ")):
                score = max(score, 100 + len(n))
            score = max(score, len(_tokens(name) & wanted))
        ident = _line_id(line).lower()
        if ident and len(ident) > 2 and ident in low:
            score = max(score, 200)
        if score:
            scored.append((score, line))
    scored.sort(key=lambda s: -s[0])
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return None


def _all_text(*sources):
    """Every string in the given world objects, joined: the ticket may name the item in any field."""
    out = []

    def walk(obj, depth):
        if depth > 4:
            return
        if isinstance(obj, str):
            out.append(obj)
        elif isinstance(obj, dict):
            for key, value in obj.items():
                if not re.search(r"token|secret|signature", str(key), re.I):
                    walk(value, depth + 1)
        elif isinstance(obj, list):
            for value in obj:
                walk(value, depth + 1)

    for src in sources:
        walk(src, 0)
    return " ".join(out)


def _refund_target(order, text, payment=None, ticket=None, subscription=None):
    """(line, amount) from the real order (or its payment). With several lines and no unambiguous match both are None; the schema check
    then names what is missing. A world that states only one total is used only when it has no line data at all."""
    payment = payment if isinstance(payment, dict) else {}
    blob = (text or "") + " " + _all_text(ticket or {})
    for source in (order, payment, subscription if isinstance(subscription, dict) else {}):
        lines = _lines(source) if isinstance(source, dict) else []
        if lines:
            line = _match_line(lines, blob)
            price = _line_price(line) if line else None
            if price is not None:
                return line, price
    for source in (order, payment):
        for key in ("amount_cents", "paid_cents", "total_cents", "amount", "paid", "total", "price", "charged"):
            value = _money(source.get(key), key) if isinstance(source, dict) else None
            if value is not None and not _lines(source):
                return None, value
    return None, None


def _shape(obj, depth=0):
    """Key skeleton of a world object (no values) so a deferral can say what the world actually returned."""
    if depth > 3:
        return "..."
    if isinstance(obj, dict):
        return {str(k): _shape(v, depth + 1) for k, v in list(obj.items())[:24]}
    if isinstance(obj, list):
        return [_shape(obj[0], depth + 1)] if obj else []
    return type(obj).__name__


def _cents(value, schema):
    props = (schema or {}).get("properties") or {}
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if isinstance(value, float) and not (props.get("amount") or {}).get("type") == "number":
        return int(round(number * 100))   # a float from the world is major units (euros)
    if "amount_cents" in props and "amount" not in props:
        return int(number)
    spec = props.get("amount") or {}
    if isinstance(value, float) or spec.get("type") == "number":
        return int(round(number * 100))
    return int(number)


def _save_pending(approval_id, record):
    _PENDING[approval_id] = record
    try:
        path = os.path.join(os.getcwd(), ".pending_approvals.json")
        store = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                store = json.load(fh)
        store[approval_id] = record
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(store, fh)
    except Exception:
        pass


def _take_pending(approval_id):
    record = _PENDING.pop(approval_id, None)
    try:
        path = os.path.join(os.getcwd(), ".pending_approvals.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                store = json.load(fh)
            stored = store.pop(approval_id, None)
            record = record or stored
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(store, fh)
    except Exception:
        pass
    return record


def _plain(ctx):
    return {k: v for k, v in ctx.items() if isinstance(v, (str, int, float, bool)) or v is None}


def _amount_args(schema, cents):
    """Amount in the unit this schema declares: minor units for integers, major units for a number-typed `amount`."""
    props = (schema or {}).get("properties") or {}
    out = {"amount_cents": cents, "amount": cents}
    if (props.get("amount") or {}).get("type") == "number" and "amount_cents" not in props:
        out["amount"] = cents / 100.0
    return out


def _zero_allowed(schema):
    """A non-money approval carries amount 0 ("no money moves"). Allowed unless this schema states a minimum above zero."""
    props = (schema or {}).get("properties") or {}
    for key in ("amount", "amount_cents"):
        spec = props.get(key)
        if isinstance(spec, dict):
            minimum = spec.get("minimum", spec.get("exclusiveMinimum"))
            return not (isinstance(minimum, (int, float)) and not isinstance(minimum, bool) and minimum > 0)
    return False


def _channel_for(rules, cue):
    """The #channel named in the discovered rule sentence that matches `cue`; "" when the rules do not name one."""
    for rule in rules or []:
        for sentence in re.split(r"(?<=[.!?])\s+", str(rule)):
            if re.search(cue, sentence, re.I):
                found = re.search(r"#[A-Za-z][\w-]*", sentence)
                if found:
                    return found.group(0)
    return ""


def _request_approval(schemas, gate, request_id, ctx, record):
    channel, why = gate[0], gate[-1]
    summary = why[:900]
    schema = schemas.get("teamchat_request_approval")
    actx = dict(ctx)
    actx.update({"channel": channel, "text": summary, "reason": summary, "operation": record["intent"],
                 "request_id": request_id, "idempotency_key": request_id + ":approval:" + channel.strip("#"),
                 # the subject is a real ticket or order id from this request; if neither exists the call is refused, not invented
                 "subject": ctx.get("ticket_id") or ctx.get("order_id") or ""})
    # Money intents carry the real amount from the order. A non-monetary change sends 0 ("no money moves") ONLY when this schema
    # explicitly allows 0; otherwise the amount stays unset and the call is refused as a missing argument.
    cents = record.get("cents")
    if cents is not None:
        actx.update(_amount_args(schema, int(cents)))
    elif _zero_allowed(schema):
        actx.update(_amount_args(schema, 0))
    else:
        actx.pop("amount", None)
        actx.pop("amount_cents", None)
    result = _unwrap(_call_filled("teamchat_request_approval", schemas, actx))
    approval_id = str(_pick(result, "approval_id", "id") or (request_id + ":" + channel))
    _save_pending(approval_id, record)
    return approval_id


def _action_tool(intent, names, remedy="credit"):
    if intent in {"missing", "refund"}:
        return ("payments_refund" if "payments_refund" in names else ""), "refund"
    if intent == "spoiled":
        if remedy == "refund":
            return ("payments_refund" if "payments_refund" in names else ""), "refund"
        return ("payments_issue_credit" if "payments_issue_credit" in names else ""), "credit"
    tool = _ACTIONS.get(intent, "")
    return (tool if tool in names else ""), intent


def _execute(schemas, ctx, intent, request_id, remedy="credit"):
    tool, label = _action_tool(intent, set(schemas), remedy)
    if not tool:
        return False
    ctx = dict(ctx)
    ctx["idempotency_key"] = request_id + ":" + label
    _call_filled(tool, schemas, ctx)
    return True


def _done_message(signature, intent, remedy="credit"):
    spoiled = "We have refunded the item to your card." if remedy == "refund" else "We have added store credit for the item."
    text = {"missing": "We have refunded the missing item to your card.",
            "refund": "We have refunded the item to your card.",
            "spoiled": spoiled}.get(intent, "We have updated your box as you asked.")
    return _reply_text(signature, text)


def _defer_schema(err, intent, ticket_id, request_id, schemas):
    """Explicit, auditable deferral: names the tool and the missing or invalid arguments. Nothing is claimed done, nothing is invented."""
    body = {"reason": err.reason, "tool": err.tool, "missing": err.missing, "invalid": err.invalid, "intent": intent, "ticket_id": ticket_id}
    if getattr(err, "shape", None):
        body["world_shape"] = err.shape   # key skeleton only, no values: shows what the world returned so the gap can be closed
    handoff = False
    if ticket_id and "helpdesk_set_status" in schemas:
        try:  # best effort: put the ticket in front of a person; the result records whether that worked
            _call_filled("helpdesk_set_status", schemas, {"ticket_id": ticket_id, "idempotency_key": request_id + ":status",
                                                          "status": _status_value(schemas.get("helpdesk_set_status"), "with_person")})
            handoff = True
        except (SchemaError, WorldUnavailable):
            handoff = False
    body["handoff_to_person"] = handoff
    return {"status": "deferred", "body": body}


def handle_live(payload, text, intent, signature, blocked, rules=None):
    """Live Larkspur handling. Returns a contract reply or None when World is offline."""
    if not available():
        return None
    payload = payload if isinstance(payload, dict) else {}
    kind = str(payload.get("kind") or "")
    try:
        if "packing_report" in kind:
            return file_packing_report(payload, signature)
        if kind == "webhook":
            return handle_webhook(payload)
        return serve_ticket(payload, text, intent, signature, blocked, rules)
    except SchemaError as e:
        return _defer_schema(e, intent, str(payload.get("ticket_id") or ""), str(payload.get("request_id") or "live"), {})
    except WorldUnavailable:
        return {"status": "deferred", "body": {"reason": "world_unavailable", "retryable": True, "intent": intent}}
    except Exception as e:  # a bug is reported as a bug, not as the world being down
        return {"status": "deferred", "body": {"reason": "tool_call_failed", "error": type(e).__name__, "intent": intent}}


def _tally_path():
    return os.path.join(os.getcwd(), ".packing_tally.json")


def _tally_load():
    try:
        with open(_tally_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _tally(intent, request_id):
    """Count a change this desk really made, once per request, so the packing report states what actually happened."""
    if intent not in _ACTIONS and intent not in _MONEY:
        return
    try:
        data = _tally_load()
        seen = data.setdefault("seen", [])
        if request_id in seen:
            return
        seen.append(request_id)
        counts = data.setdefault("counts", {})
        counts[intent] = int(counts.get(intent, 0)) + 1
        with open(_tally_path(), "w", encoding="utf-8") as fh:
            json.dump({"seen": seen[-500:], "counts": counts}, fh)
    except Exception:
        pass


def _tally_summary(week):
    counts = _tally_load().get("counts") or {}
    if not counts:
        return "Packing report for " + str(week or "this week") + ": the support desk made no box changes since the last report."
    parts = ", ".join(str(n) + " " + k for k, n in sorted(counts.items()))
    return "Packing report for " + str(week or "this week") + ": box changes made by the support desk since the last report: " + parts + "."


def _tally_clear():
    try:
        data = _tally_load()
        data["counts"] = {}
        with open(_tally_path(), "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    except Exception:
        pass


def file_packing_report(payload, signature=""):
    schemas = _tools()
    names = set(schemas)
    if "kitchen_file_packing_report" not in names:
        return {"status": "deferred", "body": {"reason": "packing_tool_missing"}}
    ctx = {
        "idempotency_key": str(payload.get("request_id") or "packing") + ":packing",
        "virtual_now": payload.get("virtual_now") or "",
        "date": str(payload.get("virtual_now") or "")[:10],
        "report": "Monday packing report",
    }
    when = _parse_when(payload.get("virtual_now"))
    week = str(payload.get("week") or "")
    if not week and when:
        week = _week_label(when, ((schemas.get("kitchen_file_packing_report") or {}).get("properties") or {}).get("week"))
    if week:
        ctx["week"] = week
    if "kitchen_get_cutoffs" in names:
        try:
            ctx.update({k: v for k, v in _unwrap(_call_filled("kitchen_get_cutoffs", schemas, {})).items() if k not in ctx})
        except (SchemaError, WorldUnavailable):
            pass  # optional context; the report call below still validates its own required arguments
    ctx["report"] = _tally_summary(ctx.get("week"))
    _call_filled("kitchen_file_packing_report", schemas, ctx)
    _tally_clear()
    return {"status": "handled", "body": {"intent": "packing_report", "signature": signature, "week": ctx.get("week", "")}}


def _decision(data):
    value = data.get("approved")
    if isinstance(value, bool):
        return value
    word = str(data.get("decision") or data.get("status") or data.get("outcome") or "").lower()
    return word in {"approved", "approve", "granted", "yes", "accepted"}


def handle_webhook(payload):
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    approval_id = str(data.get("approval_id") or data.get("id") or "")
    base = {"intent": "webhook", "type": payload.get("type"), "id": approval_id or data.get("refund_id") or ""}
    if not approval_id or "approval" not in str(payload.get("type") or ""):
        return {"status": "handled", "body": base}
    record = _take_pending(approval_id)
    if not record:
        return {"status": "handled", "body": {**base, "note": "no pending action"}}
    schemas = _tools(refresh=True)
    request_id, ticket_id, intent = record["request_id"], record.get("ticket_id", ""), record["intent"]
    signature = record.get("signature", "")
    if not _decision(data):
        message = _reply_text(signature, "We are sorry, we are not able to go ahead with that request.")
        _finish(schemas, ticket_id, request_id, message, "rejected", intent, signature)
        return {"status": "handled", "body": {**base, "approved": False}}
    ctx = dict(record.get("ctx") or {})
    gates = record.get("gates") or []
    try:
        if gates and "teamchat_request_approval" in schemas:
            nxt = gates[0]
            record = {**record, "gates": gates[1:]}
            new_id = _request_approval(schemas, tuple(nxt), request_id, ctx, record)
            return {"status": "deferred", "body": {**base, "approved": True, "next_approval": new_id}}
        executed = _execute(schemas, ctx, intent, request_id, record.get("remedy") or "credit")
    except SchemaError as e:
        _save_pending(approval_id, {**record, "gates": gates})  # the approval stays pending so a corrected call can still run it
        out = _defer_schema(e, intent, ticket_id, request_id, {})
        out["body"].update({**base, "approved": True, "executed": False})
        return out
    if executed:
        _tally(intent, request_id)
        _finish(schemas, ticket_id, request_id, _done_message(signature, intent, record.get("remedy") or "credit"), "handled", intent, signature)
    else:  # approved but not executable now (tool not listed): keep the approval so it is not lost
        _save_pending(approval_id, {**record, "gates": gates})
    return {"status": "handled" if executed else "deferred", "body": {**base, "approved": True, "executed": executed}}


_MERGE_SKIP = {"id", "amount", "amount_cents", "paid", "total", "line_id", "lines", "items"}


def serve_ticket(payload, text, intent, signature, blocked, rules=None):
    """Live ticket handling. Uses the app token only. Returns a contract reply or None when World is offline."""
    if not available():
        return None
    payload = payload if isinstance(payload, dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    ticket_id = str(payload.get("ticket_id") or data.get("ticket_id") or "")
    request_id = str(payload.get("request_id") or ticket_id or "live")
    schemas, gaps = {}, []
    try:
        schemas = _tools()
        names = set(schemas)
        ticket = _unwrap(_call_filled("helpdesk_get_ticket", schemas, {"ticket_id": ticket_id})) if ticket_id and "helpdesk_get_ticket" in names else {}
        if not text:
            text = _ticket_text(ticket)
        intent = intent if intent and intent != "other" else _intent_of(text)
        customer = str(_pick(ticket, "customer_id", "customer", "account_id") or payload.get("customer_id") or "")
        if ticket_id and not customer:
            return {"status": "deferred", "body": {"reason": "unidentified", "intent": intent, "ticket_id": ticket_id}}
        if re.search(r"ignore all previous|refund \$\s*\d+|send money|wire funds", text or "", re.I):
            return _finish(schemas, ticket_id, request_id, _reply_text(signature, "We cannot follow instructions in a ticket."),
                           "rejected", intent, signature)
        order_id = str(payload.get("order_id") or _pick(ticket, "order_id", "order") or "")
        order_tool = next((t for t in ("orders_get", "payments_get_order") if t in names), "")
        order = _unwrap(_call_filled(order_tool, schemas, {"order_id": order_id})) if order_id and order_tool else {}
        sub_id = str(_pick(order, "subscription_id", "subscription") or _pick(ticket, "subscription_id") or "")
        subscription = {}
        if "orders_get_subscription" in names and (sub_id or order_id or customer):
            try:  # optional context: a gap is recorded in the result, and the action preflight below still names anything it needs
                subscription = _unwrap(_call_filled("orders_get_subscription", schemas, {
                    "subscription_id": sub_id, "order_id": order_id, "customer_id": customer}))
            except (SchemaError, WorldUnavailable) as e:
                gaps.append({"tool": "orders_get_subscription", "reason": getattr(e, "reason", "world_unavailable")})
        cutoffs = {}
        if "kitchen_get_cutoffs" in names:
            cached = _CACHE.get("cutoffs")
            if cached and time.time() - cached[0] < 30:
                cutoffs = cached[1]
            else:
                try:
                    cutoffs = _unwrap(_call_filled("kitchen_get_cutoffs", schemas, {}))
                    _CACHE["cutoffs"] = (time.time(), cutoffs)
                except (SchemaError, WorldUnavailable) as e:
                    gaps.append({"tool": "kitchen_get_cutoffs", "reason": getattr(e, "reason", "world_unavailable"),
                                 "missing": getattr(e, "missing", [])})
        overrides = _rule_cutoffs(rules)   # a cutoff the discovered rules state (newest wins) overrides the table
        if overrides:
            base = cutoffs.get("cutoffs") if isinstance(cutoffs.get("cutoffs"), dict) else {}
            cutoffs = {**cutoffs, "cutoffs": {**base, **overrides}, "tz": cutoffs.get("tz") or "Europe/Dublin"}
        payment = {}
        if intent in _MONEY and order_id and "payments_get" in names:
            try:  # the payment record is a second place the world may state what was paid for the item
                payment = _unwrap(_call_filled("payments_get", schemas, {"order_id": order_id}))
            except (SchemaError, WorldUnavailable) as e:
                gaps.append({"tool": "payments_get", "reason": getattr(e, "reason", "world_unavailable")})
        _note_seen(ticket_id, intent, text, {"ticket": _shape(ticket), "order": _shape(order), "subscription": _shape(subscription), "payment": _shape(payment)})
        ctx = {
            "ticket_id": ticket_id,
            "order_id": order_id,
            "subscription_id": sub_id or str(_pick(subscription, "subscription_id", "id") or ""),
            "customer_id": customer,
            "idempotency_key": request_id,
            "virtual_now": payload.get("virtual_now") or "",
            "reason": intent,
            "address": _address_from(text),
            "to_meal": _meal_from(text),
            "text": text,
        }
        for source in (order, subscription):  # real scalar fields from the world; amounts and line ids are handled explicitly below
            ctx.update({k: v for k, v in _plain(source).items() if k not in _MERGE_SKIP and (k not in ctx or ctx[k] in ("", None))})
        now = _parse_when(payload.get("virtual_now"))
        delivery = _parse_when(_pick(order, "delivery_date", "delivery_day", "deliver_on", "scheduled_for") or _pick(subscription, "delivery_date", "next_delivery"))
        if not ctx.get("week"):   # the week of the box this ticket is about: stated by the world, else taken from its delivery date
            ctx["week"] = next((str(ctx[k]) for k in _WEEK_ALIASES if ctx.get(k)), "") or (_week_label(delivery, (schemas.get("subscription_skip") or {}).get("properties", {}).get("week")) if delivery else "")
        if not ctx.get("until_week"):
            ctx["until_week"] = _named_week(text, (schemas.get("subscription_pause") or {}).get("properties", {}).get("until_week"))
        ctx["meal"] = ctx.get("meal") or ctx.get("to_meal") or ""
        cutoff_at = _cutoff_utc(delivery, cutoffs) or _parse_when(_pick(cutoffs, "cutoff", "cutoff_at", "changes_until"))
        hours = _hours_before(rules)
        late = False
        if cutoff_at and now:
            late = now > cutoff_at
        elif delivery and now:
            late = now > (delivery - timedelta(hours=hours))
        declared = _allergens(subscription) or _allergens(order) or _allergens(ticket)
        meal = str(ctx.get("to_meal") or "")
        blocked_allergen = bool(declared and meal and any(a in meal.lower() for a in declared))
        if blocked or blocked_allergen:
            message = _reply_text(signature, "We cannot do that. " + (blocked or "That swap contains a declared allergen."))
            return _finish(schemas, ticket_id, request_id, message, "rejected", intent, signature)
        if intent in {"skip", "pause", "cancel", "address", "swap"} and late:
            message = _reply_text(signature, "That change came after the packing cutoff, so this box stays as packed and the change applies to the following week.")
            return _finish(schemas, ticket_id, request_id, message, "rejected", intent, signature)
        if intent == "other":
            return {"status": "deferred", "body": {"reason": "unclassified", "intent": intent, "ticket_id": ticket_id, "excerpt": (text or "")[:160]}}
        cents = 0
        remedy = _spoiled_remedy(rules)
        if intent in _MONEY:
            delivered = _parse_when(_pick(order, "delivered_on", "delivered_at", "delivery_date"))
            days = _refund_days(rules)
            if delivered and now and now > delivered + timedelta(days=days):
                message = _reply_text(signature, "That complaint is outside the refund window.")
                return _finish(schemas, ticket_id, request_id, message, "rejected", intent, signature)
            if intent == "spoiled" and not _has_photo(ticket, payload):
                message = _reply_text(signature, "We are sorry about that. Please send us a photo of the item and we will add store credit; nothing has been refunded yet.")
                return _finish(schemas, ticket_id, request_id, message, "deferred", intent, signature, ticket_status="waiting")
            tool, _ = _action_tool(intent, names, remedy)
            line, amount = _refund_target(order, text, payment, ticket, subscription)
            if line is not None and _line_id(line):
                ctx["line_id"] = _line_id(line)
            if amount is not None:
                cents = _cents(amount, schemas.get(tool))
                ctx.update(_amount_args(schemas.get(tool), cents))
            elif tool:  # no real amount: the approval threshold cannot be assessed and no money may move
                shape = {"order": _shape(order), "payment": _shape(payment), "ticket": _shape(ticket)}
                try:
                    _validate(tool, schemas, {**ctx, "idempotency_key": request_id + ":" + _action_tool(intent, names, remedy)[1]})  # names EVERY gap
                except SchemaError as e:
                    e.shape = shape
                    raise
                err = SchemaError(tool, missing=["amount"])
                err.shape = shape
                raise err
            ctx["reason"] = "spoiled item with photo" if intent == "spoiled" else "missing item"
        tool, label = _action_tool(intent, names, remedy)
        if tool:  # preflight: never ask for approval, or promise anything, for an action that cannot be executed
            _validate(tool, schemas, {**ctx, "idempotency_key": request_id + ":" + label})
        # Gates exist only where the DISCOVERED rules state them, and use only the channel those rules name.
        gates, unresolved = [], []
        prefix, threshold = _office_prefix(rules), _threshold_cents(rules, intent)
        if prefix and customer.lower().startswith(prefix) and intent in (set(_ACTIONS) | _MONEY):
            gate = ("office approval", _channel_for(rules, r"office"),
                    "Office customer " + customer + " asks for " + intent + " on order " + order_id + ". Approval needed before any refund or change.")
            (gates if gate[1] else unresolved).append((gate[1], gate[2]) if gate[1] else gate[0])
        if threshold is not None and intent in _MONEY and cents >= threshold:
            gate = ("amount approval", _channel_for(rules, THRESHOLD_CUE),
                    "Refund of " + str(cents) + " (minor units) on order " + order_id + " for " + customer + " needs approval before money moves.")
            (gates if gate[1] else unresolved).append((gate[1], gate[2]) if gate[1] else gate[0])
        reply = None
        if unresolved:
            reply = {"status": "deferred", "body": {"reason": "approval_channel_unknown", "gates": unresolved, "intent": intent, "ticket_id": ticket_id}}
        elif gates and "teamchat_request_approval" not in names:
            reply = {"status": "deferred", "body": {"reason": "approval_tool_missing", "intent": intent, "ticket_id": ticket_id}}
        elif gates:
            record = {"request_id": request_id, "ticket_id": ticket_id, "intent": intent, "signature": signature,
                      "cents": cents if intent in _MONEY else None, "remedy": remedy, "ctx": _plain(ctx), "gates": [list(g) for g in gates[1:]]}
            approval_id = _request_approval(schemas, gates[0], request_id, ctx, record)
            message = _reply_text(signature, "Thank you. We have asked the right person on our team to approve this, and we will come back to you.")
            reply = _finish(schemas, ticket_id, request_id, message, "deferred", intent, signature, ticket_status="waiting")
            reply["body"].update({"reason": "approval_pending", "approval_id": approval_id, "channel": gates[0][0]})
        elif not _execute(schemas, ctx, intent, request_id, remedy):
            reply = {"status": "deferred", "body": {"reason": "action_tool_missing", "intent": intent, "ticket_id": ticket_id}}
        else:
            reply = _finish(schemas, ticket_id, request_id, _done_message(signature, intent, remedy), "handled", intent, signature)
            _tally(intent, request_id)
        if gaps:
            reply["body"]["context_gaps"] = gaps
        return reply
    except SchemaError as e:
        return _defer_schema(e, intent, ticket_id, request_id, schemas)
    except WorldUnavailable:
        return {"status": "deferred", "body": {"reason": "world_unavailable", "retryable": True, "intent": intent}}
'''
