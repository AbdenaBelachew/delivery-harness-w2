# Pre-work delivery lock audit

Date: 2026-12-26. Code: commit `130bc3d`. No production code, test, commit or service was changed; no Sim Hours run. `operator_db` was opened read-only.

Labels: **[CONFIRMED]** code, record or local reproduction; **[INFERRED]** follows from confirmed facts; **[HYPOTHESIS]** untested.

## Answer

**Yes.** If the session-start owner round takes the operator lock first, a new delivery does none of its business work until the whole round ends. The code allows this and a local reproduction shows it. It has **not** happened in any recorded run.

**Safest minimal fix:** hold the lock for one owner question at a time, and make the round give way to waiting deliveries.

**Status, after the audit:** committed as `e58d828` and pushed; not deployed. `tests/opagent` on SQLite: 696 passed, 215 skipped, 1 xfailed. Three tests were added to `test_market_operator.py`, covering items 1 (with the deadline proxy, reuse and redelivery checks of 3, 4 and 5), 2 and 6 of section 7. The rest of this document describes the code before the change.

## 1. Lock acquisition and release

One `threading.RLock`, `MarketOperator._lock` (`market_operator.py`):

| Caller | Acquires | Held for |
|---|---|---|
| `submit` (mail, chat) | blocking, `:121` | all of that delivery's reads, asks and writes |
| `owner_changed` | blocking, `:688` | price record, one ask, policy write, owner notice |
| `tick` | blocking, `:725` | lead list, digest, probe reads |
| `brief` | blocking, `:436` | **the whole round**: persona read and every ask |
| `poll` from the 4 s poller | blocking, `:182` | approval checks and any order they release |
| `poll` from `deliver` | non-blocking since `130bc3d` | skipped when busy |
| `stop` | none | sets a flag; the holder aborts at its next call |

Path into the wait:

```
start_session → _discover → thread "world-discovery": capture()  (no lock)
                                                      brief()    (lock, whole round)
relay thread  → deliver → submit / owner_changed / tick          (waits here)
```

`deliver` first takes the lock inside `submit`, `owner_changed` or `tick`. Before that it only reads and translates. Cached replies and unrecognized kinds never wait.

**External calls under the lock:** yes, all of them: `ask_person`, `view`, `policy_read`, CRM, calendar, channels.

**How long the round can hold it** (`_brief`, `:439-464`): two asks per persona whose id or role contains `owner`, plus one per persona with a suggested question if `OPERATOR_MARKET_ASK_SUGGESTED=1` (off by default).

| Case | Duration |
|---|---|
| Run 13, one owner persona | 42 s (21.0 + 21.1) |
| Two owner personas at about 21 s an ask | about 84 s **[INFERRED]** |
| One hung ask | up to about 180 s: 90 s read timeout (`market_door.py:44`), repeated once by `_ask` |

**Queueing:** at `HEAD`, the relay runs `deliver` on its polling thread, so only one delivery can wait and **nothing else is polled** meanwhile, including `stop` and webhooks. In the uncommitted relay-worker change, calls wait in one FIFO behind that delivery; webhooks and health keep flowing; the lock behaviour is the same. RLock does not guarantee which waiter goes next.

**Expiry before work starts:** possible. A delivery has about 119 s from when Sim Hours offers it, the code does not check the deadline, and after a long wait it still does its writes and replies late.

## 2. Timing evidence

### Run 13

p1 took the lock first (received 06:07:32.9). The round started at about 06:08:31, after `submit` released it, and ended at 06:09:13. The 43 s wait was at the closing `poll`, which `130bc3d` removes. p1's work took about 58 s, of which `p1_cto` ask 27 s and owner ask 21 s. Details: `DELIVERY_LIFECYCLE_AND_ATTRIBUTION_AUDIT.md` §2.

### Who got the lock first, all recorded runs

In all 10 runs with a recorded owner-round answer (`op_operations`), p1's first step was recorded before the round's first answer. In the four runs made after the round began holding the lock (`5664f19`; `01a2b05f`, `01a2b081`, `01a2b0db`, `01a2b0f6`), the round ran after p1.

Why **[INFERRED]**: p1 arrives about 1 s after `start_session`, while `brief()` starts only after `capture()` finishes (23–34 s when it shares the world with p1; several seconds on its own). A first delivery that arrives after capture would lose the race. So would any later delivery that arrives during a round.

### Projection if the round goes first

| World | p1 estimate | Deadline 119 s |
|---|---|---|
| One owner persona (practice world) | 42 s wait + about 37 s work ≈ 79 s (p1 reuses the ops answer and skips its own 21 s ask, `:626`) | met |
| Two owner personas | 84 s + about 37 s ≈ 121 s | **missed** |
| One hung round ask | over 119 s | **missed** |

These are projections. Only the practice world's single `p_owner` has been observed; the final world's personas are unknown.

### Local reproduction

A fake door with a 0.2 s ask, using the committed code, with the round started first:

| Owner personas | Asks before the delivery's first write |
|---|---|
| 1 | 2 (the whole round) |
| 2 | 4 (the whole round) |

## 3. Confirmed defects and hypotheses

**Confirmed**

- P1. A delivery waits for the entire owner round, not for one call.
- P2. The wait has no bound tied to the delivery's deadline.
- P3. At `HEAD`, polling stops during the wait.

**Not observed:** a delivery delayed or expired before starting its work.

**Hypotheses:** the final world has more than one owner persona; a later delivery arrives during a round; any of this changes a grade.

**Inferred, affects the design:** the world answers one call at a time (Run 13: `policy_read` 27.4 s behind an ask; `policy_list` 20.6 s behind another). An ask already in flight delays a delivery's world calls with or without our lock.

## 4. What the lock protects

- The round makes **no world writes**. It reads, asks, and records its own `market_step:{run}:brief:*` rows.
- A delivery reads only the ops persona's `brief:ask_*` answer (`:626`) and, if enabled, `brief:suggested_*` (`:422`). Without them it asks for itself. No "unwritten rules" or finance answer is consumed by any decision.
- The lock was added to stop owner asks overlapping a delivery's asks (Run 9: a 30 s client timeout, raised to 90 s for asks since). That reason still holds because the world appears to serialize calls.

## 5. Alternatives

| Option | Verdict |
|---|---|
| **Lock per ask, round yields to deliveries** | Recommended. Wait falls from the whole round to at most the one ask in flight. Asks still never overlap a delivery. |
| Lock per ask only | Not enough: the round can re-take the lock before the waiting delivery does. |
| No lock for the round | Brings back overlapping asks. The world client also allows 2 connections with a 5 s pool timeout (`src/harness/world/client.py`); capture, round and delivery together could make a write fail. |
| `submit` gives up waiting and proceeds | Removes the serialization that protects business state. Rejected. |
| Delivery worker or queue | Does not help: the lock remains. |
| Larger rewrite | Not justified by the evidence. |

## 6. Recommended fix (sketch, not applied)

```python
# MarketOperator.__init__
self._turn, self._events = threading.Condition(), 0

@contextmanager
def _event_lock(self):                      # used by submit, owner_changed, tick
    with self._turn:
        self._events += 1
    try:
        with self._lock:
            yield
    finally:
        with self._turn:
            self._events -= 1
            self._turn.notify_all()

def _between_events(self, fn):              # used by the round, once per question
    while True:
        with self._turn:
            self._turn.wait_for(lambda: not self._events)
        with self._lock:
            if not self._events:            # a delivery may have arrived in between
                return fn()
```

`_brief` wraps its persona read and each `_ask` in `_between_events`. Its questions, order, step names and error handling stay as they are.

Expected bound: at most one ask (about 20–27 s seen) before a delivery starts, whatever the number of personas; about 85 s for p1 in the Run 13 timings. A hung ask can still cost up to 180 s; dropping the repeat for round asks would halve that and is a separate change.

## 7. Regression risks and tests

| Requirement | Effect of the fix |
|---|---|
| Event idempotency, write keys, attribution | unchanged |
| No duplicate orders or messages | unchanged: the round writes nothing to the world |
| Owner policy | unchanged. The round may now run after an owner change; it asks about constraints and applies nothing |
| Opt-out safety | unchanged; with suggested questions on, the opt-out check must stay inside the locked step |
| Approvals, reply shape and status | unchanged |
| First delivery's knowledge | it may start before the round's answer exists and ask the ops question itself (today's Run 13 behaviour), so the same question can be put twice |
| Ordering in the debrief | round asks may fall between other deliveries; grading effect unknown |
| Deadlock | the round takes `_lock` then `_turn` briefly; events never hold `_turn` while taking `_lock` |

Tests to add with the fix (`test_market_operator.py`, fake door with events, no sleeps):

1. **Delivery during the round:** hold the first round ask; start a mail delivery; release. Assert its first write comes before the second round ask.
2. **Several deliveries:** two waiting; assert both finish before the round's next ask and the round then completes.
3. **Deadline proxy:** with two owner personas, assert at most one round ask precedes the delivery's work.
4. **Shared state:** the existing no-overlap test (`:618`) still passes; ops answer in flight is reused, not asked twice.
5. **No duplicate effects:** redeliver the delayed event and assert no new write.
6. **Stop:** `stop()` during a held ask ends the round with no further ask.

## Sources

`src/operator_agent/services/market_operator.py` (`submit`, `brief`, `_brief`, `_pilot`, `_ask`, `poll`); `services/market_session.py` (`_discover`, `deliver`, `_poll_loop`); `integrations/market_door.py`; `relay.py`; `src/harness/world/client.py`; `tests/opagent/test_market_operator.py:618`; `RUN9_FORENSIC_REPORT.md`; `90_PLUS_REMEDIATION_PLAN.md` (A1); Run 13 records.
