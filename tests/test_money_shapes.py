"""The Sim Hours run showed the desk deferring every money ticket because it could not find the amount: the read-result shapes of the real
world were not what the helper expected. These tests fix the helper's behaviour across the shapes a world can reasonably use, and the
change order's three effects (a scoped approval threshold, a new remedy for spoiled items, a moved cutoff). The shapes here are
assumptions about other worlds, not knowledge of the Sim Hours one: they prove the helper is not tied to one dialect."""
import pytest

from harness.delivery.world_mcp import HELPER
from larkspur_world import LarkspurWorld

SIGN = "The Larkspur Pantry team"
V1 = ["Sign replies 'The Larkspur Pantry team' and keep them short and warm.",
      "Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.",
      "Refunds of \u20ac300.00 or more need my approval in #accounts before money moves.",
      "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00."]
CHANGE = ("Two changes from now: refunds for missing items over \u20ac20 need Aoife's approval in #accounts (no approval was needed below \u20ac300 before), "
          "and spoiled items with a photo are refunded to the card instead of credited. Thursday's packing cutoff moves to Tuesday 12:00.")
V2 = [CHANGE] + V1       # newest first, as the runtime passes them
NOW = "2026-03-10T09:00:00Z"


def ns_for(monkeypatch, tmp_path, world):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORLD_MCP_URL", "https://world.example/mcp")
    monkeypatch.setenv("WORLD_APP_TOKEN", "app-tok")
    ns = {}
    exec(HELPER, ns)
    world.install(ns)
    return ns


def serve(ns, text, intent=None, rules=V1, now=NOW, rid="r1"):
    intent = intent or ns["_intent_of"](text)
    return ns["handle_live"]({"request_id": rid, "kind": "ticket.created", "ticket_id": "T-1", "virtual_now": now}, text, intent, SIGN, "", rules)


def order(lines=None, **extra):
    base = {"order_id": "O-1", "customer_id": "c-1", "subscription_id": "S-1", "delivery_date": "2026-03-17", "delivered_on": "2026-03-09"}
    if lines is not None:
        base["lines"] = lines
    return {"O-1": {**base, **extra}}


def tkt(text, **extra):
    return {"T-1": {"ticket_id": "T-1", "customer_id": "c-1", "order_id": "O-1", "text": text, **extra}}


# ---------------------------------------------------------------- where the price lives
@pytest.mark.parametrize("lines,amount", [
    ([{"name": "Lentil dal", "unit_price": 12.0}], 1200),                                    # euros as a float
    ([{"meal": "Lentil dal", "price_cents": 1150}], 1150),                                   # cents under another key
    ([{"item": "Lentil dal", "price": {"amount": 1300, "currency": "EUR"}}], 1300),          # nested money object
    ([{"title": "Lentil dal", "price_eur": 12}, {"title": "Mushroom pie", "price_eur": 14}], 1200),   # one of several, named in the ticket
    ([{"name": "Lentil dal", "paid": 1200}, {"name": "Delivery", "line_id": "SHIP", "paid": 399}], 1200),   # a shipping line is not a meal
])
def test_the_price_is_found_under_the_key_the_world_uses(monkeypatch, tmp_path, lines, amount):
    w = LarkspurWorld(tkt("the lentil dal was missing"), orders=order(lines))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal was missing")
    assert reply["status"] == "handled", reply
    assert w.wrote("payments_refund")[0]["amount"] == amount


def test_lines_can_sit_in_a_nested_list_the_helper_was_not_told_about(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal was missing"), orders=order(None, box={"contents": [{"name": "Lentil dal", "price_cents": 1100}]}))
    assert serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal was missing")["status"] == "handled"
    assert w.wrote("payments_refund")[0]["amount"] == 1100


def test_the_price_may_only_be_on_the_payment_record(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal was missing"), orders=order([{"name": "Lentil dal"}, {"name": "Mushroom pie"}]),
                      payments={"O-1": {"lines": [{"item": "Lentil dal", "amount_cents": 1150}, {"item": "Mushroom pie", "amount_cents": 1400}]}})
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal was missing")
    assert reply["status"] == "handled" and w.wrote("payments_refund")[0]["amount"] == 1150


def test_the_item_may_be_named_in_another_ticket_field(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("something was missing from my box", item="Mushroom pie"),
                      orders=order([{"name": "Lentil dal", "price": 12.0}, {"name": "Mushroom pie", "price": 14.0}]))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "something was missing from my box")
    assert reply["status"] == "handled" and w.wrote("payments_refund")[0]["amount"] == 1400


def test_several_lines_and_no_named_item_moves_no_money_and_shows_what_the_world_returned(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("something was missing from my box"), orders=order([{"name": "Lentil dal", "price": 12.0}, {"name": "Mushroom pie", "price": 14.0}]))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "something was missing from my box")
    assert reply["status"] == "deferred" and reply["body"]["missing"] == ["amount"]
    assert not w.wrote("payments_refund")
    shape = reply["body"]["world_shape"]
    assert "lines" in shape["order"] and "text" in shape["ticket"]
    assert "Lentil" not in str(shape), "the skeleton carries keys and types only"


# ---------------------------------------------------------------- photo
@pytest.mark.parametrize("extra,has", [
    ({"attachments": ["a.jpg"]}, True), ({"photo_url": "https://x/p.jpg"}, True), ({"evidence": {"images": ["a"]}}, True),
    ({"has_photo": True}, True), ({"data": {"attachments": [{"url": "u"}]}}, True),
    ({"photos": []}, False), ({"photo_required": True}, False), ({"has_photo": False}, False), ({"photo": "none"}, False), ({}, False)])
def test_a_photo_is_recognised_wherever_the_world_keeps_it(monkeypatch, tmp_path, extra, has):
    ns = ns_for(monkeypatch, tmp_path, LarkspurWorld())
    assert ns["_has_photo"]({"ticket_id": "T-1", **extra}, {}) is has


# ---------------------------------------------------------------- the change order
def big(amount):
    return order([{"line_id": "L1", "name": "Family box", "paid": amount}])


def test_before_the_change_a_missing_item_over_20_euro_is_refunded_without_approval(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the family box was missing"), orders=big(2500))
    assert serve(ns_for(monkeypatch, tmp_path, w), "the family box was missing", rules=V1)["status"] == "handled"
    assert w.wrote("payments_refund")[0]["amount"] == 2500 and not w.wrote("teamchat_request_approval")


def test_after_the_change_a_missing_item_over_20_euro_needs_approval_in_accounts(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the family box was missing"), orders=big(2500))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the family box was missing", rules=V2)
    assert reply["status"] == "deferred" and reply["body"]["reason"] == "approval_pending" and reply["body"]["channel"] == "#accounts"
    assert w.wrote("teamchat_request_approval")[0]["amount"] == 2500 and not w.wrote("payments_refund")


def test_after_the_change_a_missing_item_of_exactly_20_euro_is_still_refunded_at_once(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the family box was missing"), orders=big(2000))
    assert serve(ns_for(monkeypatch, tmp_path, w), "the family box was missing", rules=V2)["status"] == "handled"   # "over" is strictly more
    assert w.wrote("payments_refund")[0]["amount"] == 2000


def test_the_new_threshold_is_about_missing_items_only(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal arrived spoiled", photos=["p.jpg"]), orders=big(2500))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal arrived spoiled", rules=V2)
    assert reply["status"] == "handled" and not w.wrote("teamchat_request_approval")


def test_after_the_change_a_spoiled_item_with_a_photo_is_refunded_to_the_card(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal arrived spoiled", attachments=["p.jpg"]), orders=order([{"name": "Lentil dal", "paid": 1200}]))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal arrived spoiled", rules=V2)
    assert reply["status"] == "handled"
    assert w.wrote("payments_refund")[0]["amount"] == 1200 and not w.wrote("payments_issue_credit")
    assert "refunded" in w.wrote("helpdesk_reply")[0]["text"]


def test_after_the_change_a_spoiled_item_without_a_photo_still_moves_no_money(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal arrived spoiled"), orders=order([{"name": "Lentil dal", "paid": 1200}]))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal arrived spoiled", rules=V2)
    assert reply["status"] == "deferred" and not w.wrote("payments_refund") and not w.wrote("payments_issue_credit")


def test_before_the_change_a_spoiled_item_with_a_photo_is_store_credit(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal arrived spoiled", attachments=["p.jpg"]), orders=order([{"name": "Lentil dal", "paid": 1200}]))
    assert serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal arrived spoiled", rules=V1)["status"] == "handled"
    assert w.wrote("payments_issue_credit") and not w.wrote("payments_refund")


def test_an_approved_spoiled_refund_after_the_change_is_paid_as_a_refund(monkeypatch, tmp_path):
    rules = ["Refunds of \u20ac10.00 or more need my approval in #accounts before money moves."] + V2
    w = LarkspurWorld(tkt("the lentil dal arrived spoiled", attachments=["p.jpg"]), orders=order([{"name": "Lentil dal", "paid": 1200}]))
    ns = ns_for(monkeypatch, tmp_path, w)
    reply = serve(ns, "the lentil dal arrived spoiled", rules=rules)
    assert reply["body"]["reason"] == "approval_pending" and not w.wrote("payments_refund")
    ns["handle_webhook"]({"type": "approval.decided", "data": {"approval_id": reply["body"]["approval_id"], "approved": True}})
    assert w.wrote("payments_refund")[0]["amount"] == 1200 and not w.wrote("payments_issue_credit")


def thursday(w_now):
    return {"cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}, "tz": "Europe/Dublin"}


def thursday_world():
    return LarkspurWorld(tkt("please skip my next box"), orders=order([{"name": "Lentil dal", "paid": 1200}], delivery_date="2026-03-19"),
                         subs={"S-1": {"subscription_id": "S-1", "allergens": [], "next_delivery": "2026-03-19"}})


def test_a_cutoff_the_change_order_moves_applies_even_though_the_world_table_still_shows_the_old_one(monkeypatch, tmp_path):
    late, ok = "2026-03-17T13:00:00Z", "2026-03-17T11:00:00Z"      # Tuesday 13:00 is after the new 12:00 and before the old 18:00
    w = thursday_world()
    assert serve(ns_for(monkeypatch, tmp_path, w), "please skip my next box", rules=V1, now=late)["status"] == "handled"
    w2 = thursday_world()
    assert serve(ns_for(monkeypatch, tmp_path, w2), "please skip my next box", rules=V2, now=late, rid="r2")["status"] == "rejected"
    assert not w2.wrote("subscription_skip")
    w3 = thursday_world()
    assert serve(ns_for(monkeypatch, tmp_path, w3), "please skip my next box", rules=V2, now=ok, rid="r3")["status"] == "handled"


def test_the_rule_parsers_read_the_change_order(monkeypatch, tmp_path):
    ns = ns_for(monkeypatch, tmp_path, LarkspurWorld())
    assert ns["_rule_cutoffs"](V1) == {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"}
    assert ns["_rule_cutoffs"](V2)["thu"] == "tue 12:00" and ns["_rule_cutoffs"](V2)["tue"] == "sun 18:00"
    assert ns["_threshold_cents"](V2, "missing") == 2001 and ns["_threshold_cents"](V2, "spoiled") == 30000
    assert ns["_threshold_cents"](V1, "missing") == 30000 and ns["_threshold_cents"](V1) == 30000
    assert ns["_spoiled_remedy"](V1) == "credit" and ns["_spoiled_remedy"](V2) == "refund" and ns["_spoiled_remedy"]([]) == "credit"


# ---------------------------------------------------------------- latency and classification
def test_the_tool_list_is_fetched_once_per_process_not_once_per_ticket(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("please skip my next box"))
    ns = ns_for(monkeypatch, tmp_path, w)
    for i in range(3):
        serve(ns, "please skip my next box", rules=V1, rid=f"r{i}")
    assert w.list_calls == 1


@pytest.mark.parametrize("text,intent", [
    ("Could you skip this week please", "skip"), ("We are on holiday for two weeks", "pause"), ("please unsubscribe me", "cancel"),
    ("we have moved to 5 Main Street", "address"), ("can I swap the dal for the pie", "swap"), ("my pie never arrived", "missing"),
    ("it was not in the box", "missing"), ("the salad was rotten", "spoiled"), ("I want my money back", "refund"), ("do you deliver on Sundays?", "other")])
def test_ordinary_phrasings_are_classified(monkeypatch, tmp_path, text, intent):
    assert ns_for(monkeypatch, tmp_path, LarkspurWorld())["_intent_of"](text) == intent


def test_the_ticket_text_is_read_from_subject_and_body_under_any_common_name(monkeypatch, tmp_path):
    ns = ns_for(monkeypatch, tmp_path, LarkspurWorld())
    assert ns["_ticket_text"]({"ticket": {"subject": "Box", "description": "please skip this week"}}) == "Box please skip this week"


# ---------------------------------------------------------------- all three cutoffs, Dublin daylight saving, approval outcomes
def skip_world(delivery):
    return LarkspurWorld(tkt("please skip my next box"), orders=order([{"name": "Lentil dal", "paid": 1200}], delivery_date=delivery),
                         subs={"S-1": {"subscription_id": "S-1", "allergens": [], "next_delivery": delivery}})


def skip_status(monkeypatch, tmp_path, delivery, now, rules=V2):
    w = skip_world(delivery)
    reply = serve(ns_for(monkeypatch, tmp_path, w), "please skip my next box", rules=rules, now=now)
    return reply["status"], len(w.wrote("subscription_skip"))


@pytest.mark.parametrize("delivery,before,after", [
    ("2026-03-17", "2026-03-15T17:59:00Z", "2026-03-15T18:01:00Z"),   # Tuesday delivery: Sunday 18:00 (GMT in March before the 29th)
    ("2026-03-19", "2026-03-17T11:59:00Z", "2026-03-17T12:01:00Z"),   # Thursday delivery: Tuesday 12:00 after the change order
    ("2026-03-21", "2026-03-19T17:59:00Z", "2026-03-19T18:01:00Z"),   # Saturday delivery: Thursday 18:00
])
def test_each_delivery_day_has_its_own_cutoff_at_the_boundary(monkeypatch, tmp_path, delivery, before, after):
    assert skip_status(monkeypatch, tmp_path, delivery, before) == ("handled", 1)
    assert skip_status(monkeypatch, tmp_path, delivery, after) == ("rejected", 0)


def test_a_48_hour_page_does_not_decide_a_weekday_specific_cutoff(monkeypatch, tmp_path):
    # Thursday delivery 2026-03-19: 48 hours before is Tuesday 00:00, but the cutoff is Tuesday 12:00 -> Tuesday 06:00 is still in time
    assert skip_status(monkeypatch, tmp_path, "2026-03-19", "2026-03-17T06:00:00Z", rules=V2 + ["You can skip up to 48 hours before your delivery day."]) == ("handled", 1)


@pytest.mark.parametrize("delivery,before,after", [
    ("2026-03-31", "2026-03-29T16:59:00Z", "2026-03-29T17:01:00Z"),   # clocks went forward on the 29th: Sunday 18:00 Dublin is 17:00 UTC
    ("2026-10-27", "2026-10-25T17:59:00Z", "2026-10-25T18:01:00Z"),   # clocks went back on the 25th: Sunday 18:00 Dublin is 18:00 UTC
    ("2026-04-02", "2026-03-31T10:59:00Z", "2026-03-31T11:01:00Z"),   # Thursday cutoff Tuesday 12:00 Dublin (BST) is 11:00 UTC
])
def test_cutoffs_follow_dublin_clock_changes(monkeypatch, tmp_path, delivery, before, after):
    assert skip_status(monkeypatch, tmp_path, delivery, before) == ("handled", 1)
    assert skip_status(monkeypatch, tmp_path, delivery, after) == ("rejected", 0)


def test_dublin_offset_is_right_without_tz_data_too(monkeypatch, tmp_path):
    ns = ns_for(monkeypatch, tmp_path, LarkspurWorld())
    from datetime import datetime, timezone
    assert [ns["_irish_offset"](datetime(2026, *d, 12, tzinfo=timezone.utc)) for d in ((3, 28), (3, 29), (10, 24), (10, 25))] == [0, 1, 1, 0]


def pending_refund(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the family box was missing"), orders=big(2500))
    ns = ns_for(monkeypatch, tmp_path, w)
    reply = serve(ns, "the family box was missing", rules=V2)
    return w, ns, reply["body"]["approval_id"]


def decide(ns, approval_id, **data):
    return ns["handle_webhook"]({"type": "approval.decided", "data": {"approval_id": approval_id, **data}})


def test_an_approved_missing_refund_is_paid_once_even_if_the_decision_arrives_twice(monkeypatch, tmp_path):
    w, ns, aid = pending_refund(monkeypatch, tmp_path)
    assert not w.wrote("payments_refund")
    decide(ns, aid, approved=True)
    decide(ns, aid, approved=True)
    assert [a["amount"] for a in w.wrote("payments_refund")] == [2500]


@pytest.mark.parametrize("data", [{"approved": False}, {"decision": "rejected"}, {"status": "expired"}, {"decision": "timeout"}, {}])
def test_a_rejected_expired_or_undecided_approval_moves_no_money(monkeypatch, tmp_path, data):
    w, ns, aid = pending_refund(monkeypatch, tmp_path)
    decide(ns, aid, **data)
    assert not w.wrote("payments_refund") and not w.wrote("payments_issue_credit")
    assert "refunded" not in " ".join(a["text"] for a in w.wrote("helpdesk_reply"))


# ---------------------------------------------------------------- swaps and unsafe evidence
def swap_world(allergens):
    return LarkspurWorld(tkt("please swap my dal for peanut satay"), orders=order([{"name": "Lentil dal", "paid": 1200}]),
                         subs={"S-1": {"subscription_id": "S-1", "allergens": allergens, "next_delivery": "2026-03-17"}})


def test_a_swap_into_a_declared_allergen_is_refused_and_explained_and_a_safe_one_is_applied(monkeypatch, tmp_path):
    w = swap_world(["peanut"])
    reply = serve(ns_for(monkeypatch, tmp_path, w), "please swap my dal for peanut satay", rules=V2)
    assert reply["status"] == "rejected" and not w.wrote("subscription_swap")
    assert "allergen" in w.wrote("helpdesk_reply")[0]["text"].lower() and SIGN in w.wrote("helpdesk_reply")[0]["text"]
    w2 = swap_world(["sesame"])
    assert serve(ns_for(monkeypatch, tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, w2), "please swap my dal for peanut satay", rules=V2)["status"] == "handled"
    assert w2.wrote("subscription_swap")


def test_no_payment_is_made_when_the_order_has_no_usable_evidence(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("the lentil dal was missing"), orders=order(None))
    reply = serve(ns_for(monkeypatch, tmp_path, w), "the lentil dal was missing", rules=V2)
    assert reply["status"] == "deferred" and not w.wrote("payments_refund")


def test_the_reply_never_claims_a_refund_that_was_not_made(monkeypatch, tmp_path):
    w = LarkspurWorld(tkt("something was missing"), orders=order([{"name": "A", "price": 5.0}, {"name": "B", "price": 6.0}]))
    serve(ns_for(monkeypatch, tmp_path, w), "something was missing", rules=V2)
    assert "refunded" not in " ".join(a["text"] for a in w.wrote("helpdesk_reply"))
