# Delivery lifecycle and case attribution audit

Date: 2026-12-26. Read-only: no run, deploy, restart, commit, configuration change or database write. This file is the only change made.

**Code audited:** `HEAD` (`ef555d4`), whose source matches the Run 13 build (`89bdae9`, later commit is documentation). The working tree also holds **uncommitted** webhook and relay-worker changes (`relay.py`, `api/app.py`, `services/webhook_inbox.py`, two test files). They were not part of Run 13 and are described separately (§1.3).

**Evidence:** source; `operator_db` opened with `mode=ro`; `operator7.log` and `debrief_run13.json` from the Run 13 session scratchpad. Labels: **[CONFIRMED]** seen in code or a record, **[INFERRED]** follows from confirmed facts, **[HYPOTHESIS]** not tested. No tests were run.

## 0. Summary

1. **[CONFIRMED]** `deliver` ends by taking the global operator lock, even with no approval waiting. Any unrelated holder delays the reply.
2. **[CONFIRMED]** In Run 13 the session-start owner round took that lock *after* p1's work and *before* p1's closing `poll()`. p1's reply waited 43 s.
3. **Correction to the earlier reports:** the owner round was *not* holding the lock when p1 arrived. p1 held it first.
4. **[CONFIRMED]** Person and lead attribution in the world-door path is correct for all Run 13 mail cases.
5. **[INFERRED]** The lock wait does not explain the 46. All replies were inside their deadlines, and Runs 10–12 (p1 about 86 s) failed the same cases.

## 1. Delivery architecture and lifecycle

### 1.1 Run 13 build

```
Sim Hours relay
   │ endpoint_inbox_next (one thread: "operator-relay")          relay.py loop / poll_once
   ▼
_handle → build_reply → handlers["deliver"](args)                message_id, run_id, deadline NOT passed on
   ▼
MarketSession.deliver                                            market_session.py:187
   1 run = latest session_start row; key delivery:{run}:{event_id}
   2 cached reply? → return it
   3 translate kind; call operator.submit / owner_changed / tick  (takes operator lock, releases it)
        └ world writes, one after another, on this same thread
   4 INSERT delivery row with the reply                          :248
   5 operator.poll(run)   ← takes the operator lock again        :250
   6 return reply
   ▼
endpoint_reply → endpoint_inbox_ack

Other threads: "world-discovery" (capture, then operator.brief) and "market-approval-poller" (4 s).
```

There is no delivery worker in this build: business work runs on the relay's polling thread. Nothing else is polled while `deliver` runs. The only queue (`_later` / `_drain`) serves `OPERATOR_MARKET_REPLY_FIRST`, which is off.

### 1.2 Answers on completion and ordering

| Question | Answer |
|---|---|
| Does `deliver` wait for all queued work, or only its own? | Its own synchronous work, **plus** whoever holds the operator lock (at step 3 and again at step 5). It does not drain a queue. |
| Can unrelated owner questions block completion? | Yes. `brief()` holds the lock for the whole round (`market_operator.py:429-432`). |
| Can business actions finish while the handler is still blocked? | Yes. That is Run 13 p1. |
| Is work marked complete before the reply? | Yes. `market_event` is `complete`, then the LinkedIn post, then the `delivery` row, then `poll()`, then transmission. The reply is stored before it is sent. |
| Can the reply be sent before this delivery's writes finish? | Not with `REPLY_FIRST` off: writes are sequential on the same thread. An approval-pending order is the designed exception; it is finished later by `poll()`. |
| Unsent or queued tasks that stop the handler returning? | None found. Only the lock. |

### 1.3 Compared with the worker-based design described

| | Described design | Run 13 build | Uncommitted working tree |
|---|---|---|---|
| Where work runs | worker | relay thread | one call-worker thread, FIFO |
| Waits for | current delivery's work | own work + global lock | same as Run 13 |
| Webhooks and health during a delivery | unknown | blocked | answered by the polling thread |
| `stop` during a delivery | unknown | waits | still waits (same FIFO) |

The uncommitted change does **not** alter the lock behaviour, so it would not have shortened p1's reply. I found no evidence that it has run against Sim Hours.

## 2. Locking and timing

### 2.1 Locks

| Lock | Held by | Scope |
|---|---|---|
| `MarketOperator._lock` (RLock, `:113`) | `submit`, `owner_changed`, `tick`, `poll`, `brief` | whole operation, including every world call in it |
| `MarketDoor._lock` | `call` (to read the client only), `open`, `close` | not held during world calls |
| `McpWorld._call_lock` | request numbering | not held during the HTTP request |

`capture()` (discovery) takes no operator lock, so it calls the world concurrently with a delivery. Its `policy_read` took 27.4 s while p1's first `ask_person` took 27.2 s. **[INFERRED]** the world serializes calls; our client does not.

### 2.2 Why p1's closing `poll()` waited (UTC)

| Time | Event | Lock holder |
|---|---|---|
| 06:07:31.6 | session start; discovery thread begins | — |
| 06:07:32.9 | p1 received; `submit` | **p1** |
| 06:07:34 → 06:08:01 | first `ask_person`: its step is `p1-mail:learn`, so it is p1's own question, not the owner round's | p1 |
| 06:08:05.9 | discovery capture record written; `brief()` is next and blocks on the lock | p1 |
| 06:08:05 → 06:08:26 | `p1-mail:ask_start` (20.8 s) | p1 |
| 06:08:30.45 | p1 marked complete | p1 |
| 06:08:30.99 | post done, delivery row stored (reply ready), lock already released by `submit` | brief takes it |
| 06:08:51.96 | `brief:ask_p_owner` recorded (21.0 s) | brief |
| 06:09:13.04 | `brief:unwritten_p_owner` recorded (21.1 s) | brief |
| 06:09:14.15 | reply sent | — |

**[CONFIRMED]** 43 s between the stored reply and the sent reply. The durations place the start of the owner round's first ask at 06:08:31.

Consequences:

- **[CONFIRMED]** The owner's answers from the session-start round arrived after p1's order was placed, so they could not inform it. `_pilot` (`:621-625`) found no briefed answer and asked p_owner itself; the round then asked p_owner again (the debrief's `near_repeat`).
- **[CONFIRMED]** Both round asks appear in the debrief at seq 40 and 44, before p1's `endpoint.called` at seq 46. **[HYPOTHESIS]** that the grader therefore counts them in p1's window.
- The order is a race. If p1 arrived after capture finished, the round would hold the lock first and p1's *work* would wait up to about 42 s before starting. **[INFERRED]**

## 3. Deadlines

Relay items carry `deadline` and `deadline_ms` (absolute epoch milliseconds). Remaining time at receipt in Run 13:

| Item | Budget left | Used | Margin |
|---|---|---|---|
| start_session | 59.1 s | 0.7 s | 58 s |
| deliver p1-mail | 118.8 s | 101.3 s | **17.5 s** |
| deliver p1-mail-dup | 119.3 s | 0.4 s | |
| deliver p2 / p3 / owner / tick | 119.2–119.4 s | 3.3 / 28.5 / 22.2 / 10.2 s | 91 s or more |
| stop | **14.3 s** | 0.8 s | 13.5 s |

- **[CONFIRMED]** The code only logs `deadline_ms` (`relay.py:166-168`). There is no maximum wait, safety margin or cancellation.
- **[CONFIRMED]** Unrelated work consumed p1's deadline (43 of 119 s).
- **[CONFIRMED]** `ask_person` has a 90 s read timeout (`market_door.py:44`) and `_ask` repeats once on `unavailable` (`market_operator.py:400-407`): one question can take about 180 s, more than a delivery's budget.
- **[INFERRED]** A timeout can leave writes done and the reply late: Sim Hours giving up does not interrupt our thread. `_send` does not inspect the reply result, so whether a late reply would be visible in our log is unknown.
- **[INFERRED]** A `stop` that arrives during a long delivery would expire: it has about 15 s and is handled only after the delivery. This also delays the halt of world writes. The uncommitted FIFO worker keeps this.
- **[INFERRED]** `McpWorld` caps its pool at 2 connections with a 5 s pool timeout (`world/client.py`). A third concurrent caller (delivery, discovery, poller) could fail rather than wait. Not observed.

Waiting only for the current delivery's work is safe here: the thing waited on (`poll`) is a re-check of approvals that the 4 s poller also performs.

## 4. Person and lead attribution

### 4.1 Identifiers that exist

| Identifier | Where | Use |
|---|---|---|
| `message_id` | relay envelope | relay reply and dedupe; the debrief keys misses by it. Never reaches `deliver`. |
| `run_id` | envelope, `start_session` args | the envelope copy is ignored; `deliver` uses the latest session row (`:151-154`) |
| `event_id` | `deliver` args | delivery and step keys; echoed in the reply. Never used as a person. |
| `lead_id`, `from_person` | mail payload | lead and person |
| sender email | **not in any observed payload** (`body, from_person, lead_id, subject`) | — |

No document available to us defines which identifier the grader uses to tie calls to a case. This audit does not assume one.

### 4.2 Resolution and use

`market_operator.py:133`: `lead = lead_id`; `person = from_person or person_id`. No sender-email fallback and no `lead_id` fallback for the person. If either is missing the event is `ignored`.

A `lead_id` fallback for the person would be wrong here: lead ids (`p1`) and person ids (`p1_cto`) differ, and channels are looked up by person.

| Operation | Identifier | Correct in Run 13 |
|---|---|---|
| ask (learn) | person | yes (`p1_cto`, `p3_sec`) |
| stage, hand-off, quote | lead | yes |
| booking | lead + `attendees` = person | yes |
| order | lead; `client_name` from `crm_list_leads` by lead; person in `request_text` | yes |
| opt-out | person | yes (`p2_ops`) |
| inbound contact | lead + person | ids correct; the use is questionable (§6) |
| email | that person's own channel (`:363-372`) | yes |
| owner notices | owner persona and channel | yes |
| stored delivery record | full args, run-scoped key | yes |
| reply | `event_id`, status, summary; summary names the person only for opt-out and call-booked | as designed |

### 4.3 Attribution defects outside the Run 13 path

- **[CONFIRMED]** The door-closed path resolves the **lead as the person**: `market_events.py` `ID_KEYS = ("prospect_id", "lead_id", "contact_id", "person_id")`, with no `from_person`. `op_optouts` holds a row for `p2` (a lead id), dated 2026-12-25, consistent with this path.
- **[CONFIRMED]** `op_optouts` is not run-scoped: `p2_ops` has been listed since an earlier practice run. This is deliberate for opt-outs, but it carries state between practice worlds that reuse ids.
- **[CONFIRMED]** `order_id` is `ord-{lead}-{run[:8]}` (`:636`): a second order for the same lead in one run would reuse it.

## 5. Idempotency

| Requirement | Status | Source |
|---|---|---|
| `event_id` claimed under a unique constraint **before** business actions | **Not met.** The delivery row is inserted after all work. `_record_event` writes a `queued` row first, but by delete-and-insert, and the duplicate check ignores that state. | `market_session.py:248`; `market_operator.py:128, 135, 280-285` |
| Duplicates repeat no business operation | Met in Run 13 (dup: 0.4 s, no world call) and by recorded steps | `:195-196`; `_step :287-299` |
| Duplicates get the original reply | Met sequentially: same stored reply | `market_session.py:195-196` |
| Stable, purpose-specific key on each write | Met: hash of run, step name, event id | `market_operator.py:311-314`; `market_door.py:47-50` |
| Retries reuse the key | Met | same |
| Delivery id not used as person or lead | Met | `:133` |
| Concurrent duplicates | Safe today only because one process handles calls serially. `_step` is check-then-call-then-insert, relying on the world's key; `deliver` ignores `_record`'s "already existed" result. | `:287-299`; `market_session.py:248` |

Further gaps:

- **[CONFIRMED by code, not observed]** After a restart mid-run the world door is closed (the token is memory-only). A delivery then goes to the event bus, gets an `accepted` reply, and that reply is cached: the market operator never handles the event, even on redelivery.
- **[CONFIRMED]** An event recorded `failed` is not retried on redelivery.
- `ExactlyOnce` (`services/exactly_once.py`) is not used by the market path.

## 6. Failed cases

Every case: relay thread → `deliver` → reply `deferred` (`DEFER=1`) → debrief `wrong_outcome`. The debrief gives no expected value, so **no cause below is confirmed**.

| Case (message_id prefix, seq) | Identity | Execution and world actions | What could produce the failure |
|---|---|---|---|
| p1-mail (`msg_2c454859`, 46) | p1 / p1_cto | learn, qualified, book `bk_1`, ask owner, quote 400000, proposal_sent, order (`live` later), email, post; then 43 s lock wait | Confirmed late but within deadline. **[HYPOTHESIS]** reply status or content, correlation, the owner round's asks inside the window, booking moving the stage before the order. |
| p1-mail-dup (`msg_8f8ec156`, 54) | same `event_id` | cached reply, no calls | Our behaviour repeats nothing. **[HYPOTHESIS]** the case inherits p1's verdict, or expects a different reply. |
| p2-optout (`msg_3facb949`, 63) | p2 / p2_ops | inbound contact, opt-out, stage `opted_out`; nothing sent | **[CONFIRMED misuse]** `crm_record_inbound_contact` is documented for a *non-opted-out colleague* after another person opts out; we call it for the person opting out (`:525-531`). Effect on the grade **[HYPOTHESIS]**. |
| p3-airgap (`msg_2514897a`, 71) | p3 / p3_sec | learn, decline email, `handed_to_owner`, Slack notice | No defect found. **[HYPOTHESIS]** correlation or reply content. |
| p-owner-change (`msg_72b47052`, 82) | no person or lead | price stored locally, ask min free size (generic answer), Slack notice; **no `crm_apply_owner_policy`** | **[CONFIRMED]** the CRM policy was never updated, because `min_free_company_size` is unavailable. **[INFERRED]** this is why `owner_change` is 0. Earlier calls with size 0 also scored 0, so no value may be invented. Policy logic unchanged by this audit. |
| p-tick (`msg_c869d743`, 96) | no person or lead | lead list, digest to owner, probe reads | **[HYPOTHESIS]** the tick expects some follow-up we do not do. No evidence which. |

## 7. Confirmed defects and open hypotheses

**Confirmed defects**

| # | Defect | Seen in Run 13 |
|---|---|---|
| D1 | `deliver` blocks on the global lock after its own work is done | yes, 43 s |
| D2 | The session-start owner round runs too late to inform the first order, and repeats an owner question | yes |
| D3 | Webhooks answered `unsupported` (addressed in the uncommitted change) | yes |
| D4 | No deadline awareness; one ask can outlast a delivery; `stop` waits behind a delivery | not triggered |
| D5 | Door-closed delivery is cached as answered and attributed to the lead | not triggered |
| D6 | Inbound-contact tool used for the opting-out person | yes |

**Unverified:** which identifier correlates a case; whether reply status or text is graded; whether webhook errors affect `exactly_once`; whether lock waits affect any grade; the p-tick and p3 expectations.

## 8. Recommended fixes, one at a time

| Order | Change | Evidence | Impact | Regression risk | Size |
|---|---|---|---|---|---|
| 1 | Make `deliver`'s closing `poll` non-blocking (D1) | Confirmed, timed | p1 about 58 s instead of 101 s; margin about 60 s. No score claim. | Low | few lines + test |
| 2 | Finish and ship the pending webhook acknowledgment on its own (D3) | Confirmed contract breach | Stops error replies and retries. Score effect unknown. | Low–medium: second thread; `_retry_pending` iterates a dict the worker changes | already written |
| 3 | Skip inbound contact for the opting-out person (D6) | Confirmed by tool description | Unknown | Low; `test_market_operator.py:522` covers the current call and would change | small |
| 4 | Keep the owner round off the delivery path: release the lock between asks, or let the first mail reuse its answer (D2) | Confirmed | Earlier requirements, less waiting | Medium: Run 9 showed concurrent ask chains miss deadlines | moderate |
| 5 | Do not cache a reply when the door is closed during a run; read `from_person` in `market_events` (D5) | Code only | Restart safety | Low–medium | small |
| 6 | Pass `deadline_ms` to the handler and bound asks by the time left (D4) | Code only | Protects slow worlds | Medium | moderate |

Not recommended: copying a 40 s cap or a 6 s margin (our measured budget is about 119 s, and fix 1 removes the observed wait), adding a `lead_id` or email fallback for the person, or a claim-first rewrite of idempotency while calls are serial.

## 9. Sources

- `src/operator_agent/services/market_session.py`: `_discover` 85-99, `_poll_loop` 101-113, `deliver` 187-251, `stop` 274-290
- `src/operator_agent/services/market_operator.py`: `_submit` 124-170, `poll` 179-205, `_step` 287-299, `_key` 311-314, `_ask` 399-409, `brief` 429-459, `_mail` 515-565, `_pilot` 600-648
- `src/operator_agent/integrations/market_door.py`; `services/market_events.py`; `services/webhook_inbox.py` (uncommitted); `relay.py` (line numbers are `HEAD`); `src/harness/world/client.py`
- Tests: `test_market_session.py:100, 262`; `test_market_operator.py:275, 382, 618`; `test_relay_webhooks.py:115` (uncommitted). `:618` checks that the owner round and a delivery never ask concurrently; no test found by name for a delivery reply delayed by the round.
- Run 13 (`01a2b0f6-1f45-75a7-a329-b6c2268a4d9a`): `op_operations` rows, `operator7.log`, `debrief_run13.json`
- Earlier reports: `RUN13_WORLD_RECORD_REPORT.md`, `RUN13_SCORING_FORENSIC_INVESTIGATION.md` (its §6.2 says the owner round already held the lock at p1 receipt; §2.2 above corrects that)

## 10. Most important finding and next change

**Finding:** p1's work was finished and its reply stored at 06:08:30. The reply left at 06:09:14 because `deliver` then waited for the global lock, which the unrelated owner round had just taken. This is a real delivery-safety defect. It is **not** shown to be the reason for any failed case.

**Smallest next change:** let the closing approval check skip when the operator is busy.

**Status, after the audit:** committed as `130bc3d` with a test in `test_market_session.py`. Later, the owner-round lock fix (`e58d828`, see `PRE_WORK_DELIVERY_LOCK_AUDIT.md`) and the webhook and relay-worker changes this document calls uncommitted (`ddd1151`) were also committed. All three are pushed; none is deployed. The rest of this document describes the code before the change.

```python
# market_operator.py
def poll(self, run: str, wait: bool = True) -> None:
    if not self._lock.acquire(blocking=wait):
        return                      # busy: the 4 s approval poller checks again
    try:
        ...                         # existing body
    finally:
        self._lock.release()

# market_session.py:250
self.operator.poll(run, wait=False)
```

Test: with the door open, hold the operator lock from another thread and deliver an unrecognized kind (it needs no lock for its own work but still reaches the closing poll); assert it returns promptly, then release the lock and assert a waiting approval is finished by a later `poll`. A new event still waits for the lock in `submit`, so this removes the wait *after* the work, not before it.

With this change the owner round's asks would also land after p1's reply instead of before it. Whether that changes grading is unknown.
