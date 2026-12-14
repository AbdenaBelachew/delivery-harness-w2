from datetime import date, timedelta
from harness.policy import *

D = date(2026, 3, 1)
def T(days=5, amt=10000, **k): return Ticket(D, D + timedelta(days=days), amt, **k)

def test_day30_in_day31_out():
    assert decide(T(30), POLICY_V1).action == "refund"
    assert decide(T(31), POLICY_V1).action == "store_credit"

def test_250_exact_no_approval_above_needs():
    assert not decide(T(amt=25000), POLICY_V1).requires_approval
    assert decide(T(amt=25001), POLICY_V1).requires_approval

def test_gift_credit_only(): assert decide(T(gift=True), POLICY_V1).action == "store_credit"
def test_defect_replacement_first(): assert decide(T(defect=True), POLICY_V1).action == "replace"
def test_final_sale_rejected(): assert decide(T(final_sale=True), POLICY_V1).action == "reject"
def test_missing_id_only_requests_id():
    o = decide(T(identified=False, injury_or_safety=True), POLICY_V1)
    assert o.action == "request_identification" and o.amount_cents == 0
def test_injury_escalates(): assert decide(T(injury_or_safety=True), POLICY_V1).action == "escalate"
def test_returns_90d():
    assert decide(T(returns_90d=3), POLICY_V1).action == "refund"
    assert decide(T(returns_90d=4), POLICY_V1).action == "escalate"
def test_kit_proportional():
    o = decide(T(kit_price_cents=20000, kit_part_cents=5000, kit_parts_total_cents=25000), POLICY_V1)
    assert o.amount_cents == 4000
def test_v2_holiday_window_and_threshold():
    d = date(2026, 11, 20)
    t = Ticket(d, d + timedelta(days=45), 16000)
    o = decide(t, POLICY_V2)
    assert o.action == "refund" and o.requires_approval
    assert decide(Ticket(d, d + timedelta(days=46), 16000), POLICY_V2).action == "store_credit"
    nh = date(2026, 6, 1)
    assert decide(Ticket(nh, nh + timedelta(days=31), 1000), POLICY_V2).action == "store_credit"
def test_v2_late_bonus_after_fee():
    p = replace(POLICY_V2, label_fee_cents=500)
    nh = date(2026, 6, 1)
    assert decide(Ticket(nh, nh + timedelta(days=40), 10500), p).amount_cents == 11000
def test_change_only_for_later_tickets():
    eff = date(2026, 11, 1)
    assert policy_for(date(2026, 10, 31), eff).version == 1
    assert policy_for(date(2026, 11, 2), eff).version == 2

# --- R5/R6/R7: behaviour is ASSUMED (see policy.py), tests pin the assumptions ---
def test_r5_defect_refunds_shipping_regular_does_not():
    o = decide(T(defect=True, shipping_cents=800), POLICY_V1)
    assert o.action == "replace" and o.shipping_refund_cents == 800
    assert decide(T(amt=10000, shipping_cents=800), POLICY_V1).amount_cents == 10000  # shipping not refunded
def test_r6_cap_on_remaining_amount():
    assert decide(T(amt=10000, already_refunded_cents=4000), POLICY_V1).amount_cents == 6000
    o = decide(T(amt=10000, already_refunded_cents=10000), POLICY_V1)
    assert o.action == "reject" and "R6" in o.rules
def test_r6_absolute_cap_and_credit_cap():
    p = replace(POLICY_V1, payout_cap_cents=5000)
    assert decide(T(amt=10000), p).amount_cents == 5000
    assert decide(T(days=40, amt=10000), p).amount_cents == 5000
def test_r7_incomplete_held_no_payout():
    o = decide(T(complete=False), POLICY_V1)
    assert o.action == "hold_incomplete" and o.amount_cents == 0
def test_r7_incomplete_deduction_mode():
    p = replace(POLICY_V1, incomplete_deduction_pct=20)
    assert decide(T(amt=10000, complete=False), p).amount_cents == 8000
def test_r7_precedence_id_and_escalation_first():
    assert decide(T(complete=False, identified=False), POLICY_V1).action == "request_identification"
    assert decide(T(complete=False, injury_or_safety=True), POLICY_V1).action == "escalate"
