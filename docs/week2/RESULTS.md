# RESULTS

_Generated from stage_ledger, orders, delivery_events and routing_changes at 2026-12-20T04:03:23+00:00. Figures are sums of recorded rows. A row whose cost_basis is `placeholder` uses the harness price table for an unknown model (default 15/75 USD per million input/output tokens) and is not a vendor invoice. A row whose cost_basis is `table` used a price configured for that model id. Token counts come from the provider response when it sent them._
## Totals
| Metric | Value |
|---|---|
| Total model cost (USD) | 0.000000 |
| Total recorded stage time (s) | 0.0 |
| Orders (live / failed / total) | 3 / 3 / 6 |
| Cost of orders that failed (USD) | 0.000000 |
| Distinct delivery requests | 51 |
| Delivery events incl. replays | 53 |

## Cost and time per stage
_none recorded_

## Cost and time per order (each order yields one mold version)
| Order | Kind | State | Cost USD | Stage time s | Wall-clock s |
|---|---|---|---|---|---|
| check-order_id | new | failed | 0.000000 | 0.0 | 4.3 |
| check-order_id-change | change | failed | 0.000000 | 0.0 | 1.4 |
| check-order-1 | new | live | 0.000000 | 0.0 | 204.9 |
| check-change-1 | change | failed | 0.000000 | 0.0 | 42.1 |
| halden-order-1 | new | live | 0.000000 | 0.0 | 165.3 |
| halden-change-1 | change | live | 0.000000 | 0.0 | 60.2 |

## Accepted changes
| Metric | Value |
|---|---|
| Accepted change orders | 1 |
| Cost per accepted change (USD) | 0.000000 |
| Time per accepted change (s, submit -> live) | 60.2 |

## Deliveries
| Run | Serving version | Status | Events | of which replays |
|---|---|---|---|---|
| unknown | - | deferred | 1 | 1 |
| unknown | v1 | deferred | 3 | 0 |
| unknown | v1 | handled | 26 | 0 |
| unknown | v1 | rejected | 2 | 1 |
| unknown | v2 | deferred | 6 | 0 |
| unknown | v2 | handled | 15 | 0 |

Amortised model cost per delivery = total model cost / distinct delivery requests = 0.000000 USD. The deliver path itself is deterministic and writes no ledger rows (no model call is recorded for any delivery).

## Routing changes
_none recorded_

## Measured cost/time per stage and model label (basis for judging routing)
_none recorded_

## Evidence validation
- delivery schedule-1: served by v1 which has no release record
- delivery TK-131: served by v1 which has no release record
- delivery TK-101: served by v1 which has no release record
- delivery TK-103: served by v1 which has no release record
- delivery TK-105: served by v1 which has no release record
- delivery TK-132: served by v1 which has no release record
- delivery TK-104: served by v1 which has no release record
- delivery TK-106: served by v1 which has no release record
- delivery TK-118: served by v1 which has no release record
- delivery TK-108: served by v1 which has no release record
- delivery TK-107: served by v1 which has no release record
- delivery TK-133: served by v1 which has no release record
- delivery TK-109: served by v1 which has no release record
- delivery TK-119: served by v1 which has no release record
- delivery TK-110: served by v1 which has no release record
- delivery TK-134: served by v1 which has no release record
- delivery TK-111: served by v1 which has no release record
- delivery TK-112: served by v1 which has no release record
- delivery TK-113: served by v1 which has no release record
- delivery TK-114: served by v1 which has no release record
- delivery TK-115: served by v1 which has no release record
- delivery TK-116: served by v1 which has no release record
- delivery TK-117: served by v1 which has no release record
- delivery TK-135: served by v1 which has no release record
- delivery TK-120: served by v1 which has no release record
- delivery TK-121: served by v1 which has no release record
- delivery TK-136: served by v2 which has no release record
- delivery TK-137: served by v2 which has no release record
- delivery TK-123: served by v2 which has no release record
- delivery TK-126: served by v2 which has no release record
- delivery TK-127: served by v2 which has no release record
- delivery TK-128: served by v2 which has no release record
- delivery TK-129: served by v2 which has no release record
- delivery TK-130: served by v2 which has no release record
- delivery TK-138: served by v2 which has no release record
- delivery TK-140: served by v2 which has no release record
- delivery again-TK-101: served by v2 which has no release record
- delivery again-TK-105: served by v2 which has no release record
- delivery again-TK-109: served by v2 which has no release record
- delivery again-TK-103: served by v2 which has no release record
- delivery again-TK-117: served by v2 which has no release record
