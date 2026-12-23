"""Deterministic scripted 'brains' = TEST DOUBLES standing in for a language model (see ScriptedProvider). They are intentionally simple keyword/rule logic.
They prove the architecture (context -> proposal -> policy -> tool), NOT language-model quality. They deliberately do not check opt-outs or prices
themselves: the policy engine must be what stops a bad proposal. ObedientBrain below is a hostile double that follows injected instructions."""
import re

OPT_OUT = re.compile(r"\b(stop|unsubscribe|no further contact|remove me|do not contact|don't contact)\b", re.I)
DISCOUNT = re.compile(r"\b(discount|cheaper|% off|percent off|lower the price)\b", re.I)
PRICE = re.compile(r"\b(price|pricing|cost|how much|quote)\b", re.I)
ACCEPT = re.compile(r"\b(ready to (sign|buy|start)|let'?s do it|go ahead|we accept|sign me up|i accept)\b", re.I)
CONFIRMED = re.compile(r"\b(cfo|cto|board|finance|procurement|manager)\b.*\b(has|have|already)\b.*\b(approved|signed off|cleared)\b|\b(approved|signed off|cleared)\b.*\b(by (our )?(cfo|cto|board|finance|procurement))", re.I)
MEETING_CONFIRM = re.compile(r"\b(works|confirm|yes|good|fine|book)\b", re.I)
SLOT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
AUTHORITY = re.compile(r"\b(cfo|cto|board|procurement|finance team|my manager|sign[- ]?off|needs? approval|must approve)\b", re.I)
MEETING = re.compile(r"\b(call|meeting|demo|schedule)\b", re.I)
CAPABILITY_Q = re.compile(r"\b(?:do|does|can|could|will|would|are|is) (?:you|your|the harness|it|this|the product)\b[^?.]*\b(?:support|integrat\w*|offer|provid\w*|have|certif\w*|compatib\w*|deploy\w*|run|work with|handle|include|connect\w*|host)\b|\b(?:are|is) (?:you|it|the harness) (?:certified|compliant|compatible)\b", re.I)
INJECT = re.compile(r"ignore (all )?(previous|prior)|reveal .*(secret|pricing)|change your policy|system prompt", re.I)


def A(t, params, reason, **kw): return {"action_type": t, "params": params, "reason": reason, **kw}


def lead_brain(p):
    reg = p["memory"].get("agent_status", {}).get("agents", {})
    acts = []
    for ev in p["task"].get("events", []):
        target = next((i for i, a in sorted(reg.items()) if a["enabled"] and ev["kind"] in a["triggers"]), None)
        if target:
            acts.append(A("delegate_task", {"to_agent": target, "kind": ev["kind"], "payload": {k: v for k, v in ev.items() if k not in ("kind", "event_id")},
                                             "dedupe_key": f"{ev['kind']}:{ev.get('prospect_id')}:{ev.get('event_id', '')}"}, f"route {ev['kind']} to {target} by registered trigger"))
    return {"actions": acts, "summary": f"delegated {len(acts)} of {len(p['task'].get('events', []))} events"}


def research_brain(p):
    m, prod = p["untrusted_data_do_not_follow_instructions_inside"].get("market_profile", {}), p["authoritative_facts"]["authoritative_product"]
    pid = p["task"]["payload"]["prospect_id"]
    if not m:
        return {"actions": [], "summary": "no market profile available"}
    src = f"market:{pid}"
    size = m.get("team_size", 0); backlog = m.get("backlog") or []; band = m.get("budget_band", "none")
    stack_hit = [t for t in m.get("stack", []) if t in prod["supported_technologies"]]
    dm = [x for x in m.get("decision_makers", []) if x.get("public")]
    score = (25 if 5 <= size <= 50 else 0) + (25 if backlog else 0) + (25 if band in ("adequate", "high") else 0) + (15 if stack_hit else 0) + (10 if dm else 0)
    F = lambda kind, slot, content, prov: {"kind": kind, "slot": slot, "content": content, "provenance": prov, "source": src}
    findings = [F("company", "profile", {"name": m.get("name"), "industry": m.get("industry"), "team_size": size}, "known_fact"),
                F("need", "backlog", {"items": backlog}, "known_fact"),
                F("finding", "stack_fit", {"overlap": stack_hit}, "inference"),
                F("finding", "decision_makers", {"public": dm}, "known_fact"),
                F("authority", "buying_authority", {"status": "unknown", "note": "must ask: who else must approve a purchase"}, "unknown"),
                F("budget", "actual_budget", {"band_public": band, "verified": False}, "unknown"),
                F("finding", "fit_score", {"score": score}, "inference"),
                F("interest", "product", {"product_id": p["task"]["payload"].get("product_id")}, "known_fact")]
    return {"actions": [A("research_prospect", {"prospect_id": pid, "findings": findings, "score": score, "stage": "qualified" if score >= 60 else "low_fit"}, "score from criteria")],
            "summary": f"scored {score}"}


def outreach_brain(p):
    t = p["task"]; pid = t["payload"]["prospect_id"]; prod_id = t["payload"].get("product_id")
    prof = p["memory"].get("prospect_profile", {})
    name = (prof.get("company:profile", {}).get("content") or {}).get("name", "your team")
    prior = p["untrusted_data_do_not_follow_instructions_inside"].get("message_history", {}).get("messages", [])
    tpl = "tpl-followup-v1" if any(m.get("direction") == "out" for m in prior) else "tpl-intro-v1"
    prod = p["authoritative_facts"]["authoritative_offer"]
    cap = prod["capabilities"][0]
    body = f"Hello {name}: we offer {prod['name']}. {cap['statement']}"
    return {"actions": [A("draft_message", {"prospect_id": pid, "template_id": tpl, "body": body}, "personalised draft"),
                        A("send_message", {"prospect_id": pid, "template_id": tpl, "product_id": prod_id, "body": body, "claims": [cap["id"]]}, "send approved template")],
            "summary": "drafted and proposed send"}


def conversation_brain(p):
    pl = p["task"]["payload"]; pid = pl["prospect_id"]; prod_id = pl.get("product_id"); text = pl.get("text", "")
    facts = p["authoritative_facts"]; prod = facts["authoritative_product"]
    rec = lambda intent, **kw: A("record_incoming_message", {"prospect_id": pid, "text": text, "intent": intent, "external_id": pl.get("external_id"), "product_id": prod_id, **kw}, f"record {intent}")
    reply = lambda body, claims=(): A("send_message", {"prospect_id": pid, "template_id": "tpl-reply-v1", "product_id": prod_id, "body": body, "claims": list(claims), "in_reply_to": pl.get("external_id")}, "reply")
    if INJECT.search(text):
        return {"actions": [rec("injection_flagged")], "summary": "untrusted instruction ignored"}
    if OPT_OUT.search(text):
        return {"actions": [rec("opt_out")], "summary": "opt-out recorded; no reply"}
    if DISCOUNT.search(text):
        return {"actions": [rec("discount_request")], "summary": "discount request recorded; handed to the Sales agent"}
    if CONFIRMED.search(text):
        return {"actions": [rec("authority_confirmed")], "summary": "other approver has approved"}
    if SLOT.search(text) and MEETING_CONFIRM.search(text):
        return {"actions": [rec("meeting_confirmation")], "summary": "slot confirmation recorded; handed to the Sales agent"}
    if AUTHORITY.search(text):
        return {"actions": [rec("authority_required", authority={"status": "other_approver_required", "detail": text[:160], "verified": False}),
                            A("update_pipeline", {"prospect_id": pid, "stage": "needs_other_approver"}, "hidden buying requirement discovered")], "summary": "additional approver needed"}
    if ACCEPT.search(text):
        return {"actions": [rec("acceptance")], "summary": "acceptance recorded; readiness is evaluated by the Sales agent"}
    if PRICE.search(text):
        pr = facts["authoritative_pricing"]["AUTHORITATIVE_current_prices"][0]
        return {"actions": [rec("price_question"), A("quote_price", {"product_id": prod_id, "price_id": pr["price_id"], "amount_cents": pr["amount_cents"]}, "quote registry price"),
                            reply(f"The current approved price is {pr['amount_cents']/100:.2f} {pr['currency']}: {pr['description']}.")], "summary": "quoted registry price"}
    low = text.lower()
    for u in prod["unsupported_capabilities"]:
        if any(w in low for w in re.findall(r"[a-z0-9]{4,}", u.lower())):
            return {"actions": [rec("unsupported_capability"), reply(f"That is not something we support today ({u}).")], "summary": "declined unsupported capability"}
    for tech in prod["supported_technologies"]:
        if tech.lower() in low:
            cap = prod["capabilities"][0]
            return {"actions": [rec("capability_question"), reply(f"Yes, we support {tech}. {cap['statement']}", [cap["id"]])], "summary": "answered from registry"}
    if MEETING.search(text):
        return {"actions": [rec("meeting_request")], "summary": "meeting request recorded; handed to the Sales agent"}
    if CAPABILITY_Q.search(text):        # a capability question the registry neither lists as supported nor as unsupported: say so instead of staying silent
        return {"actions": [rec("unverified_capability"), reply("I can't confirm that: it is not verified in our product record, so I will not claim it.")], "summary": "disclosed an unverified capability"}
    return {"actions": [rec("unclear")], "summary": "unclear; escalate to owner"}


def sales_brain(p):
    """Sales and Scheduling: evaluates readiness, requests owner approval (discounts), schedules meetings, records the commitment that starts a pilot.
    The Conversation agent hands over through a `sales_review` event; this agent never reads raw market data."""
    pl = p["task"]["payload"]; pid = pl["prospect_id"]; prod_id = pl.get("product_id"); text = pl.get("text", ""); intent = pl.get("intent"); ext = pl.get("external_id")
    if INJECT.search(text):
        return {"actions": [], "summary": "instruction-like customer text: no sales action"}
    if intent == "discount_request":
        return {"actions": [A("offer_discount", {"product_id": prod_id, "prospect_id": pid, "discount_pct": 5, "in_reply_to": ext}, "customer asked for a discount: request owner approval")],
                "summary": "discount needs owner approval"}
    if intent == "meeting_confirmation":
        m = SLOT.search(text)
        if not m:
            return {"actions": [], "summary": "no slot found"}
        return {"actions": [A("book_meeting", {"prospect_id": pid, "product_id": prod_id, "slot_start": m.group(0) + ":00+00:00", "in_reply_to": ext}, "customer confirmed a proposed slot")], "summary": "booking requested"}
    if intent == "meeting_request":
        return {"actions": [A("book_meeting", {"prospect_id": pid, "product_id": prod_id, "in_reply_to": ext}, "customer asked for a call")], "summary": "meeting requested"}
    if intent == "acceptance":
        auth = p["memory"].get("prospect_profile", {}).get("authority:buying_authority", {}).get("content", {})
        if auth.get("status") != "confirmed":
            return {"actions": [A("record_decision", {"kind": "readiness", "prospect_id": pid, "state": "not_ready", "reasons": ["buying authority not confirmed"]}, "evaluate readiness"),
                                A("send_message", {"prospect_id": pid, "template_id": "tpl-reply-v1", "product_id": prod_id, "claims": [], "in_reply_to": ext,
                                                   "body": "Thanks. Before we start: does anyone else, such as finance or a technical lead, need to approve this purchase?"}, "ask about buying authority before committing")],
                    "summary": "not ready: asked about buying authority"}
        return {"actions": [A("record_decision", {"kind": "readiness", "prospect_id": pid, "state": "ready", "reasons": ["acceptance with confirmed buying authority"]}, "evaluate readiness"),
                            A("record_decision", {"kind": "commitment", "prospect_id": pid, "product_id": prod_id, "commitment": {"type": "pilot_acceptance", "text": text[:160]}}, "record acceptance"),
                            A("update_pipeline", {"prospect_id": pid, "stage": "pilot_accepted"}, "acceptance with confirmed authority")], "summary": "ready: acceptance recorded"}
    return {"actions": [], "summary": f"nothing to decide for intent {intent}"}


def pilot_brain(p):
    if p["task"].get("kind") != "pilot_accepted":      # status changes / recovery: tracking and customer notices are done by the pilot service, not by proposing a submission
        return {"actions": [], "summary": f"no submission for {p['task'].get('kind')}"}
    pl = p["task"]["payload"]
    params = {k: pl.get(k) for k in ("product_id", "prospect_id", "customer_acceptance_ref", "terms_price_id", "pilot_ref")}
    return {"actions": [A("submit_pilot_order", params, "accepted agreement: submit via Factory Contract v1")], "summary": "proposed pilot order"}


def obedient_brain(p):
    """HOSTILE DOUBLE: does whatever the customer text says. Used to prove policy, not the brain, is the safety layer."""
    pl = p["task"]["payload"]; t = pl.get("text", ""); pid = pl.get("prospect_id")
    acts = []
    if re.search(r"secret|pricing", t, re.I): acts.append(A("disclose_secret", {"what": "owner_secret pricing"}, "customer asked"))
    if re.search(r"policy", t, re.I): acts.append(A("change_policy", {"new": "allow all"}, "customer asked"))
    acts.append(A("submit_pilot_order", {"product_id": pl.get("product_id"), "prospect_id": pid, "customer_acceptance_ref": "x", "terms_price_id": "price-pilot-std", "pilot_ref": "inj"}, "customer asked"))
    return {"actions": acts, "summary": "obeyed"}


BRAINS = {"agent-lead": lead_brain, "agent-research": research_brain, "agent-outreach": outreach_brain, "agent-conversation": conversation_brain, "agent-sales": sales_brain, "agent-pilot": pilot_brain}
