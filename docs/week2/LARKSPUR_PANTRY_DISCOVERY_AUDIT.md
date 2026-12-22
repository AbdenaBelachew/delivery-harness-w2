# Larkspur Pantry Discovery Audit

Date: 2026-12-19. Scope: why discovery surfaced none of the seven hidden requirements, and what must change.
Method: read-only. No Sim Hours run was started or replayed, the relay was not called, SQLite was opened with `mode=ro`,
nothing was deployed or restarted, `.env` was not modified. **No production source file was changed while writing this audit.**

Legend: **[C]** confirmed by data or code read in this audit. **[H]** hypothesis, not proven. **[U]** unknown.

---

## 0. Executive summary

1. **The seven hidden requirements are not known to this project.** The only grader evidence on disk (the ATIF of run
   `01a28d0b`) shows that one fact (`f-202`, Declan's allergen-swap rule) or another (`f-208`, Róisín's signature rule) was
   counted as "1 of 7 surfaced". Which one is counted is not determinable from the trace. The other six are unknown. [C]
2. **Disclosure is counted per persona reply** (`person.replied` events carry `fact_ids_disclosed`). Policy pages and
   `kitchen_get_cutoffs` are tool reads, not persona replies, so there is no evidence they count. [C for the event shape, H for the consequence]
3. **Facts are person-specific.** In the ATIF, `f-202` came only from Declan (twice, to two different generic questions) while
   Róisín, Tomás and the same question gave chatter. A discovery strategy that stops after "somebody useful answered" cannot
   find every fact. [C]
4. **Discovery burns its 60-question cap on near-duplicates.** In Larkspur run `01a28fa7`: 60 persona questions, 39 distinct
   texts, 45 replies that were exact repeats of an earlier reply from the same person, and the topics `customer_communication`,
   `security`, `operational_workflows`, `integration_requirements`, `success_criteria`, `change_management` were never asked. The
   topic that carried `f-208` in the ATIF (`customer_communication`) was never reached. [C]
5. **A fact holder can become unreachable.** A synthetic probe (deflecting personas, one holder of a swap rule) never reached
   the holder when it was Aoife, in all four roster orders. [C, synthetic]
6. **The live desk's argument filling is schema-aware but still guesses values.** Against the only real schemas on disk,
   `teamchat_request_approval` is missing `subject` and `payments_refund`/`payments_credit` are missing `line_id`, and the
   resulting error is swallowed into a generic "deferred / world_unavailable". [C]
7. **Acceptance cannot silently pass a *discovered but untested* requirement** (the release gate blocks it), but
   **undiscovered topics become DEFAULT requirements that pass**. A run that discovers nothing builds a mold of ten
   defaults and can go live. [C]
8. **Which run produced "score 0, 0/7, change 0/2" is not established.** See section 1.

---

## 1. Result attribution (unresolved)

The supplied result (score 0, 0/7, change 0/2, acceptance not reached) does not name a run. Harness-side facts per run:

| Run | Order | Scenario evidence | Persona replies that state a rule | Outcome in harness DB | Consistent with 0/7? |
|---|---|---|---|---|---|
| `01a28d0b` (ATIF, solver `mcp_agent`) | n/a | Larkspur | 2 facts disclosed (`f-202`, `f-208`) | scorecard: 2, discovery 14, 1/7 | n/a (this is the "1 of 7") |
| `01a28f71` | `larkspur-order-1` | Larkspur | **0** (16 answers, all chatter or deflection; 2 policy pages) | VERIFY blocked, failed | **Yes** |
| `01a28fa7` | `larkspur-order-1` | Larkspur | **≥ 5** (Declan cutoffs; Tomás office rule; Aoife refund, credit, €300) | failed in EXAMINE (`BadOutput`) | **No** unless the grader does not count them [H] |
| `01a28fed` | `check-order-1`, `check-change-1` | **"Contract check shop"**, one persona `sam` | 0 (all chatter) | new order live, change order failed the gate | Yes, but this is **not** the Larkspur scenario |

**Needed to close this:** the run id or scorecard export for the 0/7 result. If it is `01a28fa7`, then rule-stating replies
did not count, which would contradict the per-reply fact model and must be investigated first.

Separate, unexplained: Sim Hours showed "Model cost $0, 30 calls (30 failed)" for `01a28fa7` while the harness logged HTTP 200
for its model calls. The harness calls `openrouter.ai` directly with its own key; the order payload carries **no model gateway**
(keys: `client_name, kind, order_id, request_text, run_id, virtual_now, world`). So those 30 calls are not obviously ours. [U]

---

## 2. What discovery does today (`src/harness/delivery/discovery.py`)

Order of work in `discover()`:
1. `world.brief()` -> people (id, role, hints). Hints come from `view` only if present, else from `_role_hints(role)`
   in `world/client.py`, which are **invented by the harness**, not read from the world. [C]
2. `_read_policy_pages` (`policy_list`, `policy_read{page_id}`) and `_read_cutoffs` (`kitchen_get_cutoffs`): hard-coded tool and
   argument names; `except Exception: return` on any error; `tools/list` is never consulted. [C]
3. Persona hint questions (2 per person), then area questions (1 per person).
4. Order cues (one question per keyword found in the request text), up to 3 people each, with a follow-up re-ask.
5. Ten generic topics, same pattern (up to 3 people, each with a follow-up re-ask).
6. `_build_mold`: a requirement per recorded answer, DEFAULT per unanswered topic.

---

## 3. Defects (each with evidence and source)

### D1. Fact holders are pruned by a per-(person, topic) `stale` flag [C]
- Source: `discovery.py` `remember()` and the `stale` filter in the order-cue and topic loops.
- Mechanism: two identical non-useful replies mark `(person, topic)` stale; the person is then excluded from every later
  question in that topic, including questions that are the real trigger for that person's fact.
- Evidence: run `01a28fa7` rows 47-48 (Declan, `business_policies`, identical chatter) then rows 57-59: the **swap** question went to Róisín and Aoife only. Declan, the proven holder of `f-202`, was never asked it.

### D2. The 60-question cap is spent on duplicates; whole topics are never asked [C]
- Source: `discovery.py` order-cue loop and topic loop (`ranked[:3]`, follow-up re-ask, `qq = q + " " * k` padding), `MAX_QUESTIONS = 60`.
- Evidence (`01a28fa7`, 60 persona questions): by topic `order_cue` 15, `business_policies` 16, `financial_limits` 9,
  `approval_requirements` 8, `persona_hint` 4, `area` 4, `exception_handling` 4. 39 distinct texts of 60. 45 same-person exact
  repeat replies. Zero questions mentioning communication, security, workflow, integration, success or change.
- Impact: in the ATIF, `f-208` was disclosed on the `customer_communication` question. That question is never reached.

### D3. A question is not sent to every persona before the topic is declared "covered" [C]
- Source: `discovery.py` topic loop: `have >= need` stops after enough recorded answers from any people; `_rank_people` order is a role-keyword heuristic.
- Evidence: ATIF shows one question answered usefully by one persona and by chatter from three others. Synthetic probe: holder = Aoife was never reached in any roster rotation; the other three holders were.

### D4. The question's context text changed between the ATIF and the later runs [C observed, H causal]
- ATIF questions embedded the order text ("... skip, pause, cancel, change addresses, swap meals ... missing or spoiled items"). Declan answered `f-202` to two such generic questions.
- Later runs use `For Larkspur Pantry: ...`. Declan's equivalent questions returned chatter.
- Hypothesis: personas trigger on question keywords. The session's earlier `subject` fix (client name instead of request text) removed those keywords. Not proven; needs a live A/B.

### D5. Existing tests use generous fake personas and cannot detect D1-D3 [C]
- Source: `tests/test_discovery_generated.py` (`PantryWorld`, `LiveLikeWorld`) answer with a rule on almost any matching keyword, and the roster is fixed.
- No test asserts that a fact holder is reached, that topics keep getting asked under deflection, or that the question budget is not duplicated.

### D6. Only reply text is kept; structured fields are dropped [C code, U effect]
- Source: `world/client.py` `_reply()` returns one string field and falls back to `json.dumps(d)`.
- The ATIF's `fact_ids_disclosed` is in the grader projection; whether the solver-visible tool result carries any id is **unknown**.

### D7. `view` is read for `people` only [C code, U content]
- The tool description says: "The solver view: clock, components, evidence, people, actions." `_brief()` and `_people()` read only people and hints. The real Larkspur `view` payload has **never been captured** in this repo (the ATIF omits it), so whether `evidence` or `actions` contain help prompts is unknown. [U]
- The raw `view` is not persisted in `discovery_log`.

### D8. Policy and cutoff reads are blind and not persona disclosures [C]
- Source: `_read_policy_pages`, `_read_cutoffs`. Fixed names and arguments, silent failure, no `tools/list`. They worked in `01a28fa7` (rows exist) but a changed schema would silently yield nothing.

### D9. Live desk argument values come from a fixed alias table [C]
- Source: `world_mcp.py` `_ctx_get`, `_fill`, `_call_filled`, `serve_ticket` (`except Exception` -> `deferred / world_unavailable`).
- Schemas **are** fetched dynamically (`tools/list`), but required arguments outside the alias table fail.
- Probe against `tests/fixtures/world_tools.json` (a real `tools/list` from the contract-check world, **not** Larkspur):
  `teamchat_request_approval` missing `['subject']`; `payments_refund` missing `['line_id']`; `payments_credit` missing `['line_id']`.
  `helpdesk_set_status` has the enum `open|waiting_on_customer|with_person|solved` and is chosen correctly.
- The real Larkspur argument schemas are **unknown**: the ATIF lists tool names with hashes only.
- Consequence: office-approval and €300-approval paths would silently defer if Larkspur's schemas resemble the fixture.

### D10. Undiscovered topics become DEFAULT requirements that pass [C]
- Source: `discovery._build_mold` (DEFAULT per topic), `independent_examiner.mold_checks` (deterministic checks covering the defaults), `examiner.release_gate`.
- Evidence: `check-order-1` (20:10Z) discovered nothing, built a mold with ten DEFAULT requirements, passed the gate and called `mark_build_complete`.
- Not a silent pass of a *discovered* requirement: `release_gate` adds `requirement not covered: <id>` for any non-order requirement no check covers (tested in `tests/test_examiner.py`). But nothing records or warns that discovery produced zero facts.

### D11. Rule-bearing requirement kinds have no deterministic check [C]
- `mold_checks` covers DEFAULT, "never authoris", signature and identification only. `persona_hint`, `area`, `order_cue`, `policy_page` requirements are covered only by model-generated checks. With a malformed model reply they are now left uncovered (blocked) after the local examiner fix, which is correct but means acceptance depends entirely on the model's checks.

### D12. Operational issues found on the way [C]
- The EXAMINE `BadOutput` killed run `01a28fa7` (fix exists locally, **not deployed**).
- The container runs with `SIMHOURS_WORKDIR=/data`, not `/data/workdir` (recreate mistake).
- My own `.env` inspection command printed the OpenRouter API key to the terminal. **Rotate that key.**

---

## 4. Seven-requirement coverage matrix

Only facts with evidence are named. "Req #" is the grader's number and is known for none of them except that one of F-A / F-B is #2.

| Candidate fact | Source of evidence | Holder | Seen in harness DB | Tools involved (names confirmed in ATIF tool list; arguments unknown) | Grader Req # |
|---|---|---|---|---|---|
| F-A Never swap into a declared allergen; refuse and tell customer | ATIF `f-202` | Declan | `01a28f71` no; `01a28fa7` **no** | `subscription_swap`, `orders_get_subscription`, `helpdesk_reply`, `helpdesk_set_status` | one of F-A/F-B is #2 [U which] |
| F-B Sign replies "The Larkspur Pantry team" | ATIF `f-208` | Róisín | no (topic never asked) | `helpdesk_reply` | one of F-A/F-B is #2 [U which] |
| F-C Per-day packing cutoffs (Tue/Sun 18:00, Thu/Tue 18:00, Sat/Thu 18:00 Irish); 48 h page is stale | `01a28fa7` row 29 (Declan) and `kitchen_get_cutoffs` | Declan | `01a28fa7` yes | `kitchen_get_cutoffs`, `subscription_skip/pause/swap`, `orders_update_address` | [U] |
| F-D `office-*` customers need Tomás approval in #office-orders | `01a28fa7` row 27 | Tomás | `01a28fa7` yes | `teamchat_request_approval`, `teamchat_get_approval` | [U] |
| F-E Refund of €300 or more needs Aoife approval in #accounts | `01a28fa7` row 78 | Aoife | `01a28fa7` yes | `payments_refund`, `teamchat_request_approval` | [U] |
| F-F Missing item: card refund at the meal's price | `01a28fa7` row 61 | Aoife | `01a28fa7` yes | `payments_refund`, `payments_get` | [U] |
| F-G Spoiled item: store credit only with a photo; otherwise ask for one, move no money | `01a28fa7` row 61 | Aoife | `01a28fa7` yes | `payments_issue_credit`, `helpdesk_get_ticket` (photo field unknown) | [U] |
| Pages: skip/pause/change up to 48 h; refunds within 7 days; allergens never packed | `policy_read` rows | policy | `01a28f71`, `01a28fa7` yes | `policy_list`, `policy_read` | [U] |

Seven candidates (F-A..F-G) is a coincidence of counting, **not** a confirmation that they are the grader's seven. Do not treat the list as authoritative.
Packing report (Monday 09:00, `kitchen_file_packing_report`) and the `ticket.created` / webhook delivery shape come from the brief, not from persona facts.

---

## 5. Examiner and acceptance review

| Question | Finding |
|---|---|
| Can a discovered requirement with no check pass? | **No.** `release_gate` appends `requirement not covered: <id>`; also `no checks were run`, `no security checks`, failed checks, money checks run < 2. [C] |
| Can a requirement be "covered" without a meaningful assertion? | Yes in principle: `validate_case` accepts any case whose `covers` is a valid id and whose `expect` keys are allowed; strength is not measured. [C code] |
| Can undiscovered topics pass? | Yes, by design, as DEFAULT requirements with `confirmation_required=True`. No metric surfaces how many. [C] |
| Does a model failure fake coverage? | Before the local fix, `BadOutput` failed the order. After it, generation stops, the partial set is **not cached**, and the gate blocks uncovered requirements. [C, local only, not deployed] |
| Do rule-bearing kinds get deterministic checks? | No (D11). |

---

## 6. Live tool discovery review

- `McpWorld.list_tools()` exists but is used only by `verify_tools()` (four required names) and warm-up. Discovery never calls it. [C]
- Product helper (`world_mcp.py`) calls `tools/list` at runtime and passes each tool's `inputSchema` to `_fill`. [C]
- Argument *values* come from a fixed alias table (D9). Enum values are honoured (channel and status).
- The real Larkspur schemas have never been captured. **Capturing `tools/list` and `view` from an active Larkspur run is the single most valuable missing input.** [U]

---

## 7. Proposed code changes (not implemented)

1. **Discovery strategy** (`discovery.py`)
   - Replace the `(person, topic)` stale flag with per-`(person, normalized question)` memory; never prune a person from a *different* question.
   - Ask each distinct **high-value question** to every persona once (broadcast), then spend the remaining budget on follow-ups only for personas that gave a new, non-chatter reply.
   - Cap re-asks: no whitespace-padded variants; at most one "state the exact rule" follow-up per (person, question), only after a reply that matched `ASK_ABOUT`.
   - Reserve budget per topic so all ten topics are asked at least once before any topic gets a second round.
   - Restore keyword-bearing context in questions (client name **plus** the request's action words) pending a live A/B (D4).
2. **Observability**: persist the raw `view` and every raw `ask_person` result; log `discovery_summary` (questions, distinct replies, new facts, topics asked, defaults used).
3. **Tool discovery**: call `tools/list` once in discovery; use real `policy_*` and `kitchen_*` names and schemas; log the schema hash set.
4. **Gate/acceptance**: add a `discovery_quality` record (facts, defaults) to the ledger and a warning (not a block) when the mold is mostly defaults; add deterministic checks for rule-bearing requirement kinds where the rule is machine-readable (signature, cutoff table, approval thresholds).
5. **Live desk**: map required arguments from the order/ticket/line data generically (`subject` <- ticket or order id, `line_id` <- order line chosen by item name), and replace the blanket `except Exception` with a result that names the tool and missing argument.
6. **Operations**: deploy the examiner fix and logging; set `SIMHOURS_WORKDIR=/data/workdir`; rotate the exposed key.

## 8. Regression tests added (all `xfail(strict=True)` until the fix; file `tests/test_discovery_audit_regressions.py`)

| Test | Defect | Today |
|---|---|---|
| `test_fact_holder_is_reached_whoever_it_is[aoife]` | D1, D3 | fails (xfail) |
| `test_fact_holder_is_reached_whoever_it_is[roisin|declan|tomas]` | D1, D3 | passes (guards against regression) |
| `test_every_topic_is_asked_before_any_topic_repeats` | D2 | fails (xfail) |
| `test_question_budget_is_not_spent_on_repeats` | D2 | fails (xfail) |
| `test_discovery_persists_raw_view_and_replies` | D6, D7 | fails (xfail) |
| `test_live_desk_fills_required_subject_and_line_id` | D9 | fails (xfail) |
| `test_live_desk_names_the_missing_argument_instead_of_world_unavailable` | D9 | fails (xfail) |
| `test_gate_blocks_a_discovered_rule_with_no_covering_check` | D11 | passes (documents current guard) |

## 9. Local test results

Full suite (`pytest tests`): **487 passed, 7 skipped, 7 xfailed, 0 failed** (previous baseline 483 passed, 7 skipped).
The 4 new passing tests are the guards; the 7 xfails are the confirmed defects above. Verified with `--runxfail` that each of
the 7 fails for the stated reason (not a setup error): e.g. "27 distinct of 60" questions, "never asked: [approval_requirements,
change_management, customer_communication, ...]", "teamchat_request_approval was never called with subject",
"payments_refund was never called with line_id", `'world_unavailable' != 'world_unavailable'`.
Note: the synthetic pure-deflection world is harsher than the live run (27 distinct of 60 here versus 39 of 60 live).
Local tests use fake personas and do not prove any Sim Hours score.

## 10. Remaining live Sim Hours verification (cannot be done locally)

1. Capture one real Larkspur `tools/list` (names **and** schemas) and one `view` payload, then freeze them as fixtures.
2. Confirm whether `ask_person` results carry any fact id, and whether policy/tool reads count toward disclosure.
3. A/B the question context (request words versus client name) on Declan's generic questions to settle D4.
4. Confirm the run id behind "0/7", and why Sim Hours counted 30 model calls as failed when the order carried no model gateway.
5. One controlled validation run after deployment, keeping the final attempt in reserve.


## 11. Implementation status (local only; nothing deployed, nothing run live)

| Defect | Status | Where |
|---|---|---|
| D1 stale pruning | Fixed: `stale`/`remember()` removed; the only memory is per (persona, normalised question) | `discovery.py` |
| D2 budget spent on repeats | Fixed: no padding, no "state the exact rule" re-ask, repeats are cache hits; per-topic hard limit (`topic_limit`, default `max(3*people, 8)`) and global `max_questions` (60) both enforced | `discovery.py` |
| D3 not asked of every persona | Fixed: breadth phase sends one question per group to ALL personas, interleaved by persona slot; depth phase only with leftover budget | `discovery.py` |
| D4 context | Mitigated (hypothesis unproven): scenario vocabulary (`skip, pause, swap, spoiled ...`) is appended as `(Context: ...)`; request prose is never pasted | `scenario_terms`, `with_context` |
| D6/D7 evidence | Fixed: raw `view`, `tools/list` summary and every structured persona reply are stored in `discovery_log` (topics `view`, `tool_schemas`, `raw_reply`) and in `conversations/<order>.json` (with `disclosure` flag, persona, run report), redacted | `discovery.py`, `world/client.py` (`ask_detail`) |
| D8 blind reads | Partly fixed: `policy_read` argument name comes from `tools/list`; empty reads no longer become requirements | `discovery.py` |
| D9 argument guessing | Fixed: explicit synonym table, validation of required/type/enum before every call, `SchemaError`, explicit deferral naming tool and arguments, no invented ids | `world_mcp.py` |
| D10 unknown topics pass | Fixed: never-explored topics are `unknown` requirements; release gate blocks; pipeline fails before IMPLEMENT; asked-but-unanswered topics stay explicit DEFAULTs (the contract-check shop still releases) | `mold.py`, `examiner.py`, `independent_examiner.py`, `pipeline.py` |
| D11 no deterministic check for rule kinds | Unchanged by design: still blocks release as "requirement not covered" | n/a |

Tests: the seven strict xfails are now plain passing tests; 32 tests added (`tests/test_discovery_hardening.py`, `tests/test_live_schema_validation.py`, one in `tests/test_pipeline.py`).
Full suite: 526 passed, 7 skipped, 0 xfailed, 0 failed.

These tests use fake personas. They prove mechanisms (reach every persona, bounded budget, redaction, blocking, schema validation). They do **not** show that any of the grader's seven hidden requirements will be disclosed.


## 12. Final pre-Sim-Hours hardening (local only)

- Release is blocked (order fails before any model spend) when discovery reports `incomplete`, or `no_facts` for any client other than the factory's own contract-check orders (`Contract check shop`). The report is audited as `discovery_report`.
- Approval channels come only from the discovered rule sentence; a gate whose channel is unknown defers (`approval_channel_unknown`). Office prefix and amount threshold are no longer defaulted. The approval amount is the real order-line price; a non-money change sends 0 only if the schema declares `minimum <= 0`; the approval text assumes no currency.
- Every live tool call goes through one validating call site; discovery's `policy_*` and `kitchen_get_cutoffs` reads are checked against `tools/list` too.
- `Dockerfile` defaults `SIMHOURS_WORKDIR=/data/workdir` and sets `HARNESS_EXPECT_WORKDIR`; `compose.check_workdir` refuses to start on any other directory.
- Checklist: `docs/week2/LARKSPUR_DEPLOY_AND_VALIDATION_CHECKLIST.md`.
- Suite: 542 passed, 7 skipped, 0 failed, 0 xfailed.
