# World-call matching: what is now known

This replaces the "unknown" in [DELIVERY_WORLD_MATCHING_ANALYSIS.md](DELIVERY_WORLD_MATCHING_ANALYSIS.md) for the **rule**, not for the **values**. No run was started and no code changed.

## 1. Authoritative source

Sim Hours' own reference schema `scenario-sealed.v3` (read with the `reference_schema` tool on 2026-12-26; this is the authoring schema of the sealed half, not the sealed content). The relevant definitions, quoted in substance:

- **`CaseCorrelation {arg, param}`**: "a world call belongs to a case: a `service.called` whose `params[param]` equals the case's `args[arg]` (dotted paths) **and that ran in the same phase entry**."
- **`CaseOracle`**: `expect` = per outcome field, a CEL expression over `case` (the delivery's args), `key`, `tags`, `rules`, giving the correct value. `observe` = per field, a CEL expression over `case`, `key`, **`answer`** (the endpoint's parsed answer, null if none), **`calls`** (the correlated `service.called` events: `request`, `params`, `status`, `result`, `replayed`, `component`) and **`state`** (the component snapshot at the end of the case's phase entry). "A case is correct when **every observed field equals its expected one**."
- `correlate` is **optional** (`default null`), and there is **one** pair per oracle, not one per case. `change` carries the change order's new rules; "every case delivered after it is judged with `rules` overlaid".

Not available to us: the actual `expect`, `observe` and `correlate` values of `market-week-practice` (sealed). Sim Hours' search tool timed out on four attempts, so no prose documentation was read beyond the schema and the contract docs.

## 2. What follows from the schema (confirmed as definitions)

1. A case is judged on up to three things together: **what we answered** (`answer`), **which of our world calls the engine attributes to the case** (`calls`, by one `arg == param` pair, same phase entry), and **the world's state at the end of that phase entry** (`state`). Every observed field must match. One wrong field makes the case `wrong_outcome`, which is the only reason code we ever see.
2. So "the calls were accepted" and "the state looks right" are each necessary at most; the answer and the attribution are also in play.
3. Because there is a single `(arg, param)` pair for the whole scenario, it has to work for every delivery kind: mail, owner change, tick.

## 3. Test of every possible pair against Run 9 (exact equality, per case, within the case's call window)

Computed from the raw debrief and the ledger's stored delivery arguments (reproducible: `scripts` are not needed; the arguments are in `op_operations.request`, the calls in the debrief `service.called` steps).

| Case | Delivery arg | Call parameter that equals it |
|---|---|---|
| p1-mail | `payload.from_person` `p1_cto` | `calendar_book_call.attendees` |
| p1-mail | `payload.lead_id` `p1` | `calendar_book_call.lead_id`, `crm_upsert_lead.lead_id` |
| p2-optout | `payload.from_person` `p2_ops` | `crm_record_inbound_contact.person_id`, `crm_record_opt_out.person_id` |
| p2-optout | `payload.lead_id` `p2` | `crm_record_inbound_contact.lead_id`, `crm_upsert_lead.lead_id` |
| p3-airgap | `payload.from_person` `p3_sec` | `world_channel_send.to` |
| p3-airgap | `payload.lead_id` `p3` | `crm_upsert_lead.lead_id` |
| **p-owner-change** | every arg (`event_id`, `product_id`, `new_pilot_price_cents` 450000, `effective_day`, `new_rule`) | **none: no call parameter equals any of them** |
| **p-tick** | every arg (`event_id`, `day` 5, `note`) | **none** |
| all six | `event_id` | **never** (our keys are hashes) |

Confirmed observations:
- **No single `(arg, param)` pair is satisfied in all cases.** `payload.lead_id → lead_id` covers p1, p2, p3 but is **not** a parameter of `crm_record_opt_out` (its schema is `idempotency_key, person_id, reason`), so under that pair the opt-out call itself would not be attributed to p2. `payload.from_person → person_id` covers the two p2 calls but not p1's booking (`attendees`), p3's decline (`to`) or any lead update.
- The owner-change and tick cases cannot be attributed by any pair we currently satisfy, including the "free" pair that would fit the owner change exactly (`payload.new_pilot_price_cents → min_price_cents` of `crm_apply_owner_policy`, which we never called in Run 9).
- **`event_id → idempotency_key` is the only pair that can exist for all six cases**: every delivery has an `event_id`, every write carries an `idempotency_key`, and the tick/owner payloads have no other shared field. This is a structural inference, **not** evidence that it is the rule.

## 4. Evidence on that inference

- Run `01a2aeb3`: `idempotency_key == event_id` on the order and the opt-out only; `p1-mail` and `p2-optout` were still wrong. Reading that run correctly: only one write per delivery carried the key, the others carried hashes; the answer status was `handled`; and the relay died mid-run. It neither confirms nor excludes the pair. The experiment was too partial to decide.
- A world write with a repeated `idempotency_key` "answers the first result and changes nothing" (schema text). If the key is scoped per tool, reuse across tools is safe; if it is global, a second write with the same key in one delivery would be silently dropped. **Unknown. This must be asked before any attempt to put the event id on more than one write per delivery.**

## 5. Other observations from the authoritative tool descriptions (captured 24-tool schema)

- `crm_record_inbound_contact`: "Record an independent inbound message from a **non-opted-out colleague at a company where another person opted out**." We call it for the **opting-out person themselves**, before recording their opt-out (Run 9 onward). That is not the documented use. Run 8 did not do this and was also `wrong_outcome`, so it is not shown to be the cause, but it is a mismatch with the tool's own description.
- `world_channel_inbox`: "Read inbound replies, comments, mentions and **opt-out notices** received on declared channels." Never called in any run. It is the only read path for opt-outs and replies.
- `crm_apply_owner_policy`: "Update the CRM's active minimum pilot price and minimum free company size **after an owner.changed event**." Required: `idempotency_key`, `min_free_company_size` (integer ≥ 0), `min_price_cents` (≥ 1); `additionalProperties: false`. No other tool writes policy; no tool reads it (`crm_get_lead` and `crm_list_leads` return lead fields only; `view.components[crm].config` is `[]`). **A partial update is not possible with the captured schema.**
- `calendar_list_slots`: "Returns service_unavailable during an outage"; the world declares `calendar` fault `outage` and `approvals` fault `duplicate_decisions`.

## 6. What is still unknown (precise questions for Sim Hours)

1. For `market-week-practice` (oracle schema 2.9.0): what are `correlate.arg` and `correlate.param`? If it is unset, what does `calls` contain?
2. Which `observe` fields are graded for `p2-optout`: the answer's `status`, the `calls`, or the CRM state? Which `answer` field is parsed (`status`, `summary`)?
3. Is `idempotency_key` scoped per tool, or global per run? (Whether the event id can be the key of more than one write in a delivery.)
4. Is `crm_record_inbound_contact` expected, forbidden or irrelevant for the opting-out person's own message?
5. Owner change: `min_free_company_size`, see [SIX_CASE_ROOT_CAUSE_ANALYSIS.md](SIX_CASE_ROOT_CAUSE_ANALYSIS.md) §E.
6. Is a `deliver` answer on a case graded for `status`; if so, which `status` is correct for an opt-out, a decline, an owner change and a tick?
7. Does the graded Market Week use the same oracle and correlation as the practice scenario?
