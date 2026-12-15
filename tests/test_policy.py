from datetime import date, timedelta
from harness.product.policy import *

D = date(2026, 3, 1)
def T(days=5, amt=10000, **k): return Ticket(D, D + timedelta(days=days), amt, **k)

def test_day30_in_day31_out():
    assert decide(T(30), POLICY_V1).action == "refund"
    assert decide(T(31), POLICY_V1).action == "store_credit"
    assert decide(T(60), POLICY_V1).action == "store_credit"
    assert decide(T(61), POLICY_V1).action == "reject"
def test_late_defect_after_day60_still_replaced():
    assert decide(T(200, defect=True), POLICY_V1).action == "replace"
    assert decide(T(366, defect=True), POLICY_V1).action == "reject"

# --- the ten official examples (amounts in cents) ---
def E(days, amt, **k): return decide(T(days, amt, **k), POLICY_V1)
def test_E1(): o = E(13, 18000); assert (o.action, o.amount_cents, o.requires_approval) == ("refund", 17200, False) and o.rules == ("R5", "R1")
def test_E2(): o = E(16, 42000); assert (o.amount_cents, o.requires_approval) == (41200, True) and "R10" in o.rules
def test_E3(): o = E(55, 16000); assert (o.action, o.amount_cents) == ("store_credit", 15200)
def test_E4():
    o = E(1, 4500, defect=True, shipping_cents=695)
    assert o.action == "replace" and o.shipping_refund_cents == 695 and o.fallback_refund_cents == 5195
def test_E5(): assert E(5, 2000, final_sale=True).rules == ("R4",)
def test_E6(): assert E(5, 1000, identified=False).action == "request_identification"
def test_E7(): o = E(10, 9000, gift=True); assert (o.action, o.amount_cents) == ("store_credit", 8200)
def test_E8(): assert E(20, 11000, injury_or_safety=True).action == "escalate"
def test_E9():
    o = E(12, 12000, kit_price_cents=12000, kit_part_cents=6000, kit_parts_total_cents=14000)
    assert o.amount_cents == 4343 and "R12" in o.rules
def test_E10(): assert E(8, 3500, returns_90d=4).action == "escalate"

def test_250_exact_no_approval_above_needs():
    assert not E(5, 25800).requires_approval   # net 25000
    assert E(5, 25801).requires_approval
def test_approval_applies_to_credit():
    assert E(40, 30000).requires_approval
def test_open_dispute_escalates(): assert E(5, 1000, open_dispute=True).action == "escalate"
def test_missing_id_only_requests_id():
    o = decide(T(identified=False, injury_or_safety=True), POLICY_V1)
    assert o.action == "request_identification" and o.amount_cents == 0
def test_returns_90d():
    assert E(5, 10000, returns_90d=3).action == "refund"
def test_merchant_error_no_label_fee():
    assert E(5, 10000, merchant_error=True).amount_cents == 10000

# --- change order (v2): tickets opened after the change ---
def test_v2_E1_needs_approval_E3_credit_16720():
    assert (lambda o: (o.amount_cents, o.requires_approval))(decide(T(13, 18000), POLICY_V2)) == (17200, True)
    assert decide(T(55, 16000), POLICY_V2).amount_cents == 16720
def test_v2_holiday_window():
    d = date(2026, 11, 20)
    assert decide(Ticket(d, d + timedelta(days=45), 16000), POLICY_V2).action == "refund"
    assert decide(Ticket(d, d + timedelta(days=46), 16000), POLICY_V2).action == "store_credit"
    nh = date(2026, 6, 1)
    assert decide(Ticket(nh, nh + timedelta(days=31), 10000), POLICY_V2).action == "store_credit"
def test_change_only_for_later_tickets():
    eff = date(2026, 11, 1)
    assert policy_for(date(2026, 10, 31), eff).version == 1
    assert policy_for(date(2026, 11, 2), eff).version == 2

def test_r6_cap_on_remaining_amount():
    assert E(5, 10000, already_refunded_cents=4000).amount_cents == 5200
    o = E(5, 10000, already_refunded_cents=10000)
    assert o.action == "reject" and "R6" in o.rules
def test_r7_incomplete_15pct():
    assert E(5, 10000, complete=False).amount_cents == 8500 - 800
def test_r7_precedence_id_and_escalation_first():
    assert decide(T(complete=False, identified=False), POLICY_V1).action == "request_identification"
    assert decide(T(complete=False, injury_or_safety=True), POLICY_V1).action == "escalate"
