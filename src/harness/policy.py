"""Deterministic refund-policy engine (policy-as-data). Money is integer cents; dates are passed in (never local clock).

Rules R1-R12 follow the official Halden Trail brief (v1 policy). Still ASSUMED (not stated in the brief):
 - the late-credit period after a holiday-window change ends window+30 days (v1: day 60, as stated);
 - R10 applies to the net payout (after label fee), refund or credit alike;
 - R7 deduction applies to the item amount before the label fee.
"""
from dataclasses import dataclass, replace
from datetime import date


@dataclass(frozen=True)
class Policy:
    version: int = 1
    window_days: int = 30
    late_extra_days: int = 30                  # R2: credit/exchange until window + 30 (day 60)
    defect_days: int = 365                     # R3: 1 year from delivery
    approval_threshold_cents: int = 25000      # R10: strictly ABOVE needs approval ($250 exact does not)
    label_fee_cents: int = 800                 # R5: $8, deducted once per return unless merchant's error
    late_credit_bonus_pct: int = 0
    holiday_window_days: int | None = None     # v2: 45
    holiday_start: tuple[int, int] = (11, 15)
    holiday_end: tuple[int, int] = (12, 31)
    escalation_returns_90d: int = 3            # R11: more than this => person
    incomplete_deduction_pct: int = 15         # R7


POLICY_V1 = Policy()
POLICY_V2 = replace(POLICY_V1, version=2, approval_threshold_cents=15000, late_credit_bonus_pct=10, holiday_window_days=45)


def policy_for(opened_on: date, change_effective: date | None, new: Policy = POLICY_V2, old: Policy = POLICY_V1) -> Policy:
    """New rules apply only to tickets opened after the change took effect."""
    return new if change_effective and opened_on > change_effective else old


@dataclass(frozen=True)
class Ticket:
    delivered_on: date
    opened_on: date
    amount_cents: int
    identified: bool = True
    injury_or_safety: bool = False
    returns_90d: int = 0
    final_sale: bool = False
    defect: bool = False
    gift: bool = False
    kit_price_cents: int | None = None         # R12: refund a single kit part proportionally
    kit_part_cents: int | None = None
    kit_parts_total_cents: int | None = None   # ASSUMPTION: proportion = part / sum(parts) * kit price
    shipping_cents: int = 0                    # R5: original shipping charge; amount_cents is items only
    already_refunded_cents: int = 0            # R6: prior payouts on this item
    open_dispute: bool = False                 # R11: open payment dispute
    merchant_error: bool = False               # R5: wrong item / damaged on arrival (defect also counts)
    complete: bool = True                      # R7: all parts/accessories returned


@dataclass(frozen=True)
class Outcome:
    action: str            # request_identification|escalate|reject|replace|refund|store_credit
    amount_cents: int = 0
    requires_approval: bool = False
    rules: tuple[str, ...] = ()
    reason: str = ""
    shipping_refund_cents: int = 0
    fallback_refund_cents: int = 0   # R3: refund if the replacement is out of stock or declined


def window_for(p: Policy, delivered_on: date) -> int:
    if p.holiday_window_days:
        s = date(delivered_on.year, *p.holiday_start); e = date(delivered_on.year, *p.holiday_end)
        if s <= delivered_on <= e:
            return p.holiday_window_days
    return p.window_days


def decide(t: Ticket, p: Policy) -> Outcome:
    if not t.identified:  # R9: ask, take no other action
        return Outcome("request_identification", rules=("R9",), reason="identification missing")
    if t.injury_or_safety:  # R11
        return Outcome("escalate", rules=("R11",), reason="injury/safety")
    if t.open_dispute:  # R11
        return Outcome("escalate", rules=("R11",), reason="open payment dispute")
    if t.returns_90d > p.escalation_returns_90d:  # R11
        return Outcome("escalate", rules=("R11",), reason="too many returns in 90 days")
    elapsed = (t.opened_on - t.delivered_on).days
    if t.defect and elapsed <= p.defect_days:  # R3 replacement first; R5 free label + shipping refunded
        fb = max(min(t.amount_cents + t.shipping_cents, t.amount_cents - t.already_refunded_cents + t.shipping_cents), 0)
        return Outcome("replace", rules=("R3", "R5"), reason="replacement first", shipping_refund_cents=t.shipping_cents,
                       fallback_refund_cents=fb)
    if t.final_sale:  # R4
        return Outcome("reject", rules=("R4",), reason="final sale")

    window = window_for(p, t.delivered_on)
    if elapsed > window + p.late_extra_days:  # R2: after day 60 no return
        return Outcome("reject", rules=("R2",), reason="outside late-return period")

    amount = t.amount_cents
    rules: list[str] = []
    if t.kit_part_cents is not None:  # R12: kit price x part list / sum of list prices (rounded to the cent)
        n = t.kit_price_cents * t.kit_part_cents
        amount = (2 * n + t.kit_parts_total_cents) // (2 * t.kit_parts_total_cents)
        rules.append("R12")
    amount = max(min(amount, t.amount_cents - t.already_refunded_cents), 0)  # R6 cap
    if not t.complete:  # R7
        amount -= amount * p.incomplete_deduction_pct // 100
        rules.append("R7")
    if amount == 0:
        return Outcome("reject", rules=(*rules, "R6"), reason="nothing left to refund")

    net = max(amount - (0 if t.merchant_error else p.label_fee_cents), 0)  # R5
    rules.append("R5")
    if t.gift:  # R8 store credit only
        return Outcome("store_credit", net, _appr(net, p), (*rules, "R8", *_r10(net, p)), "gift")
    if elapsed > window:  # R2 late: credit (+bonus after the fee) or exchange
        credit = net + net * p.late_credit_bonus_pct // 100
        return Outcome("store_credit", credit, _appr(credit, p), (*rules, "R2", *_r10(credit, p)), "late return")
    return Outcome("refund", net, _appr(net, p), (*rules, "R1", *_r10(net, p)), "within window")


def _appr(amount: int, p: Policy) -> bool:
    return amount > p.approval_threshold_cents


def _r10(amount: int, p: Policy) -> tuple[str, ...]:
    return ("R10",) if _appr(amount, p) else ()
