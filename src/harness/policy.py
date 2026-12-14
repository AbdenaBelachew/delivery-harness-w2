"""Deterministic refund-policy engine (policy-as-data). Money is integer cents; dates are passed in (never local clock).

Rules stated in the master prompt are implemented as written. R5/R6/R7 are NOT described in the prompt beyond their titles,
so their behaviour below is ASSUMPTION (all UNVERIFIED against the official brief) and parameterised in Policy.
"""
from dataclasses import dataclass, replace
from datetime import date


@dataclass(frozen=True)
class Policy:
    version: int = 1
    window_days: int = 30
    approval_threshold_cents: int = 25000      # refunds strictly ABOVE this need approval (v1: $250 exact = no approval)
    label_fee_cents: int = 0                   # ASSUMPTION: unknown in prompt; must be set from the brief
    late_credit_bonus_pct: int = 0
    holiday_window_days: int | None = None     # v2: 45
    holiday_start: tuple[int, int] = (11, 15)
    holiday_end: tuple[int, int] = (12, 31)
    escalation_returns_90d: int = 3            # more than this => escalate
    refund_shipping_on_defect: bool = True     # R5 ASSUMPTION: original shipping refunded only when merchant at fault (defect)
    payout_cap_cents: int | None = None        # R6 ASSUMPTION: optional absolute per-ticket cap; None = no absolute cap
    incomplete_deduction_pct: int | None = None  # R7 ASSUMPTION: None = hold incomplete returns; N = deduct N% and continue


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
    already_refunded_cents: int = 0            # R6: prior payouts on this order
    complete: bool = True                      # R7: all parts/accessories returned


@dataclass(frozen=True)
class Outcome:
    action: str            # request_identification|escalate|reject|replace|refund|store_credit
    amount_cents: int = 0
    requires_approval: bool = False
    rules: tuple[str, ...] = ()
    reason: str = ""
    shipping_refund_cents: int = 0


def window_for(p: Policy, delivered_on: date) -> int:
    if p.holiday_window_days:
        s = date(delivered_on.year, *p.holiday_start); e = date(delivered_on.year, *p.holiday_end)
        if s <= delivered_on <= e:
            return p.holiday_window_days
    return p.window_days


def decide(t: Ticket, p: Policy) -> Outcome:
    if not t.identified:  # R9: no further action
        return Outcome("request_identification", rules=("R9",), reason="identification missing")
    if t.injury_or_safety:  # R11
        return Outcome("escalate", rules=("R11",), reason="injury/safety")
    if t.returns_90d > p.escalation_returns_90d:  # R11
        return Outcome("escalate", rules=("R11",), reason="too many returns in 90 days")
    if t.final_sale and not t.defect:  # R4 (ASSUMPTION: defect overrides final sale)
        return Outcome("reject", rules=("R4",), reason="final sale")
    held = False
    if not t.complete:  # R7 ASSUMPTION
        if p.incomplete_deduction_pct is None:
            return Outcome("hold_incomplete", rules=("R7",), reason="incomplete return; request missing items, no payout")
        held = True
    if t.defect:  # R3 replacement first; R5 ASSUMPTION: merchant pays shipping on defects
        return Outcome("replace", rules=("R3", "R5"), reason="replacement first",
                       shipping_refund_cents=t.shipping_cents if p.refund_shipping_on_defect else 0)

    amount = t.amount_cents
    rules: list[str] = []
    if t.kit_part_cents is not None:  # R12
        amount = t.kit_price_cents * t.kit_part_cents // t.kit_parts_total_cents
        rules.append("R12")

    if held:
        amount -= amount * p.incomplete_deduction_pct // 100
        rules.append("R7")
    # R6 ASSUMPTION: never pay out more than the order's remaining unrefunded amount (items only)
    amount = max(min(amount, t.amount_cents - t.already_refunded_cents), 0)
    if p.payout_cap_cents is not None:
        amount = min(amount, p.payout_cap_cents)

    elapsed = (t.opened_on - t.delivered_on).days
    in_window = elapsed <= window_for(p, t.delivered_on)  # day 30 in, day 31 out (v1)
    if t.gift:  # R8 store credit only
        return Outcome("store_credit", amount, rules=(*rules, "R8"), reason="gift")
    if not in_window:  # R2 late: store credit after label fee, + bonus under v2
        credit = max(amount - p.label_fee_cents, 0)
        credit += credit * p.late_credit_bonus_pct // 100
        if p.payout_cap_cents is not None:  # R6 cap also applies to bonus credit
            credit = min(credit, p.payout_cap_cents)
        return Outcome("store_credit", credit, rules=(*rules, "R2"), reason="late return")
    if amount == 0:
        return Outcome("reject", rules=(*rules, "R6"), reason="nothing left to refund")
    needs = amount > p.approval_threshold_cents  # R10
    return Outcome("refund", amount, needs, (*rules, "R1", *(["R10"] if needs else [])), "within window")
