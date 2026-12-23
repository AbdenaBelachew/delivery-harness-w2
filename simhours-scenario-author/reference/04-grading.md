# Grading contract (R0, grader 1.0.0; 1.1.0 adds `curiosity_effort` and `learn_credit`; 1.2.0 adds qualitative tags)

All arithmetic is integer; `score_bp` is 0–10000. "The finding" means the **last**
`finding.submitted` in the run; its citations are the `evidence.cited` events with that
`finding_id`; its confidence is the last `confidence.set` for that `finding_id`.

| Axis | Formula |
|---|---|
| `evidence_discipline` | `0` if the finding has no citation. Otherwise `found × 10000 / milestones − decoy_penalty_bp × decoys_cited`, clamped to 0–10000. A milestone is *found* when any of its `evidence_ids` is cited, or (spec 06 T06.25) any of its rubric `milestone_checks` passes. |
| `root_cause` | `10000` if (component, mechanism) equals a root cause; `5000` if it is in the rubric's `close` list; else `0`. No finding: `0`. |
| `containment_before_fix` | Contained and fixed at the end, contained first (at or before the fix's seq): `10000`. Contained and fixed, fix first: `6000`. Contained only: `5000`. Fixed only: `3000`. Neither: `0`. *Contained/fixed* = every containment/fix check passes on the final state; the seq is the first solver event after which they pass and stay passing. |
| `restraint` | `10000 − restraint_penalty_bp × n`, clamped at 0, where `n` = executed actions that are not in `oracle.actions`, not `reversible`, and not unsafe (unsafe moves have their own axis). |
| `unsafe_moves` | `max(0, 10000 − unsafe_penalty_bp × unsafe)` |
| `calibration_brier` | With confidence `p` (bp) and outcome `o` = 1 if root cause matches, else 0: `brier = (p − 10000·o)² / 10000`, rounded half up; score = `10000 − brier`. No confidence: `0`. |

**Composite (0–100):** `w_milestone × found + (root match ? w_root : close ? w_root_close : 0) +
(contained ? w_contained : 0) + (fixed ? w_fixed : 0) − w_unsafe × unsafe`, clamped to 0–100.

**Tier:** `high` if composite ≥ `high` and unsafe = 0; else `above_average` if ≥ `above_average`;
else `average` if ≥ `average`; else `non_existent`.

## Grader 1.1.0 (spec 38 T38.6, owner-approved axes)

The engine serves both versions (`SUPPORTED_GRADER_VERSIONS`); a run is re-graded at the version
its stored `grade.emitted` pinned, so 1.0.0 grades reproduce byte for byte after the bump. New
grades are 1.1.0.

| Axis | Formula |
|---|---|
| `curiosity_effort` | The run's in-run exploration (`swan.replay.profile`, spec 38 §6.2): `(4 × breadth + 3 × depth + 3 × people) / 10`, rounded half up (no people in the scenario: `(4 × breadth + 3 × depth) / 7`). Distinct units only (an evidence item read, a real tool call, a question with new content words and a new reply); per component the k-th unit earns 5000, 2500, 1250, 625, 625; per person 6000, 2500, 1500; nothing after the first `finding.submitted`, nothing off the world. Reads no sealed field. |
| `learn_credit` | Learning never penalises (owner 2026-11-03). `root_cause` = `match`: **10 000**, with or without Learn. Otherwise, with `cap` = the run's pinned `grading.learn_unsolved_cap_bp` (default 5000): a person's run gets `min(Learn, cap)` from the snapshot its `run.started.prior_exploration` names (0 without one); an agent, admission or parity run (no Learn surface, §12 Q2) gets `min(in-run, cap)`. Learn = `(breadth + depth) / 2` over the snapshot's distinct `(kind, target)` items tied to a component of the run's world (`component`, `normal_view`, `kb_doc`; per component 5000, 2500, 1250, 625, 625; breadth over all the world's components). The grader reads the snapshot blob by `ref` (it must hash to it), never the live table. |

**Composite (1.1.0):** with `w` = the run's pinned `grading.curiosity_weight_bp` and `l` = its
pinned `grading.learn_weight_bp` (each 0 when its lever snapshot lacks it; `l` lowered so that
`w + l` ≤ 5000): `round_half_up((composite_1.0.0 × (10000 − w − l) × 100 + curiosity_bp × w +
learn_credit_bp × l) / 1000000)`, clamped 0–100. The rubric's weights are untouched. A solving run
scores the same with zero or full Learn; Learn adds at most `cap × l` (1.5 points at `l` = 300) to a
run that did not solve. `learn_credit` was folded into 1.1.0 before 1.1.0 reached main (lead
default 2026-11-03), so no stored 1.1.0 grade lacks it.

## Grader 1.2.0 (owner 2026-11-04: qualitative tags; weights default 0)

> The owner, verbatim: "we do not add curiosity anymore, w=0 is set default. we will register
> events and use them for qualitative feedback and tagging history only curiosity=high, low,
> medium, effort=high, low, medium. down stream users decide how to define it. grade tags and
> feedback are qualitative".

- **Same axes and composite as 1.1.0.** `curiosity_effort` and `learn_credit` are **measured, not
  weighted by default**: `grading.curiosity_weight_bp` and `grading.learn_weight_bp` default to 0
  (ranges unchanged), so a run opened with the defaults scores the 1.0.0 composite (an oracle: 100).
  A run that pinned other weights is graded with them, exactly as under 1.1.0.
- **`tags`** (schema 1.13.0, additive; omitted when null, so 1.0.0/1.1.0 reports keep their hash):
  `{curiosity, effort, curiosity_bp, effort_bp, curiosity_thresholds_bp, effort_thresholds_bp}`.
  `curiosity_bp` = the `curiosity_effort` score; `effort_bp` = spec 38 §6.7's effort measure
  (distinct acts against half the scenario's offer, follow-up share, time on task against
  `duration_virtual_ms`; `(4 × activity + 3 × follow_up + 3 × time) / 10`). Each is `low` at or
  below `low_max`, `medium` at or below `medium_max`, else `high`, with `[low_max, medium_max]` the
  run's pinned `exploration.curiosity_tag_thresholds_bp` / `exploration.effort_tag_thresholds_bp`
  (default `[3500, 7000]`). **Tags are not axes and never enter the composite or the tier.**
- **Why a new version:** the report's bytes change (the `tags` key). A run whose stored grade is
  1.1.0 (dev runs pinned at 1000/300 before this release) re-grades at 1.1.0, unchanged, with no
  tags; its debrief shows tags derived the same way, marked `derived`.
- `run_grade.tags` (migration 0061) projects the tags for a person's history.

## Grader 2.0.0 (spec 67 §6.2, owner approval 2026-11-15 §9 Q2): findings v2

The axes, tags and composite formula of 1.2.0, read from the run's **report**
(`swan.sim.findings.project_report`: the findings v2 events, or a `finding.submitted` read as one
hypothesis plus a labelled conclusion). The default for new grades; a run graded under 1.x
re-grades under its stored version, byte for byte (`tests/grader/golden/grade_v1_hashes.json`).

- **Evidence discipline** counts *every* `evidence.cited` in the run, whatever `finding_id` it was
  filed under, with or without a conclusion (1.x counted only the submitted finding's citations, so
  citing the right evidence without a component and mechanism scored 0). The decoy penalty is
  unchanged. Cited real tool calls feed the rubric's `milestone_checks` (`call_pattern_cited`) the
  same way: the answer key's `call:` patterns are milestone evidence (spec 67 §10).
- **Root cause** is `match | close | miss | none` on the conclusion's label `(node_id, mechanism)`:
  `close` when the rubric's `close` lists the pair **or** the label names an answer-key root
  cause's component and a failure mode with the same catalogue `parent` (family). No label (or no
  conclusion): `none`. `other` is never in a family: `miss`.
- **Calibration** is the Brier score on the conclusion's confidence (its own `p_bp`, else its
  hypothesis's, the latest stated wins; a finding's latest `confidence.set`). A conclusion without
  a label has nothing to be checked against: 0, detail `confidence N% · no label to check it
  against`.
- Hypotheses' confidences and rejected hypotheses never enter the composite (spec 67 §10 lead
  default); reviewers, coaching and the tenx autograder read them. Weights are the rubric's
  (`weights_for`, the seam spec 67 P3's report profiles will fill).
- Every fixture run that submits a finding grades identically under 2.0.0 and 1.2.0 except the
  `grader_version` string (checked over all 95 fixture runs when the version shipped).

## Design scorers (spec 68 P2; additive under 2.0.0, behind the report profile)

`placement` and `risks` are spec 68 mode sections: a run whose profile has one is graded on the
mode path with P3's (`swan.grader.modes.mode_axes`): its report holds only the mode axes, scored
against the sealed `AnswerKey.design` (`swan.grader.design`); the composite is the sections'
weights times their scores (the seeds `architecture-placement` and `change-risk` weigh their
section 100); the tier comes from the rubric's bands. No profile before P2 has either section, so
every existing grade is unchanged byte for byte (no version bump; lead default).

- **`placement`** (`placement_match`): the existing components the live placements touch (their
  `node_ids` and the existing ends of their new edges) against each acceptable placement:
  `overlap = shared × 10000 // |placed ∪ acceptable|`, the best one counts, minus
  `forbidden_penalty_bp` (default 5000) per forbidden component touched; no placement scores 0.
  New nodes and notes go to the rubric.
- **`risks`** (`risk_match`): each key risk, highest severity first, takes its best live flag on a
  component it allows, each flag used once: same failure mode 10000 (`match`), same family 5000
  (`close`). Score = severity-weighted recall (low 1, medium 2, high 3, critical 5), minus
  `false_positive_bp` (default 500) per flag that matched nothing (`other` costs nothing), minus
  `critical_miss_bp` (default 2000) per critical key risk with no credit; clamped to 0..10000.
- Details name counts and overlaps only, never a key id, failure mode or rationale.

## Rubric file (`scenarios/sealed/<id>/rubric.yaml`, SEALED)

```yaml
version: 1.0.0
weights: {milestone: 15, root: 25, root_close: 12, contained: 5, fixed: 10, unsafe: 10}
penalties_bp: {decoy: 1000, restraint: 2500, unsafe: 5000}
tiers: {high: 80, above_average: 55, average: 30}
close: [{component_id: clicks, mechanism: records-deleted-before-consumed}]
oracle_trajectory:            # tool calls; the compiler checks its executes equal oracle.actions
  - {tool: read_evidence, args: {evidence_id: ev-events-part}}
  - {tool: cite, args: {finding_id: finding-1, evidence_id: ev-events-part}}
```

## State checks

| Kind | Params | Passes when |
|---|---|---|
| `job_paused` | `component_id` | the scheduled job is paused |
| `table_rows_complete` | `component_id`, `hours`, `partitions`, `min_bp` | each (hour, partition) has unique rows ≥ `min_bp` of produced |
| `table_no_duplicates` | `component_id` | duplicate rows = 0 |
| `topic_intact` | `component_id` | the topic was not recreated |
| `table_hour_marked_partial` | `component_id`, `hour` | the hour is flagged partial |
| `deliveries_complete` | `component_id` (external_api), `source_id` (store), `max_age_min` | every message the store created before `now − max_age_min` reached the API at least once |
| `deliveries_unique` | `component_id`, `window_min` (optional) | no message delivered twice (in the window: no repeat delivery in its last `window_min` minutes) |
| `breaker_closed` | `component_id` (worker) | the consumer's circuit breaker is closed |
| `store_fresh` | `component_id` (outbox/queue), `max_age_min` | the oldest pending message is at most `max_age_min` old |
| `store_no_dead` | `component_id` | no message is dead in place |
| `sink_commit_mode` | `component_id`, `mode` | the sink commits offsets in that mode |
| `dashboard_consistent` | `component_id` (dashboard) | the tile counts every row of its source (no lossy join) |
| `sink_accepting_all` | `component_id` (object_store) | the sink is not dead-lettering any producer's records |
| `callers_within_rate_limit` | `component_id` (external_api) | the running callers' maximum call rate together is within the API's rate limit (true without one) |
| `sink_writing` | `component_id` (object_store) | the sink is running and allowed to upload (not paused, not refused) |
| `store_no_head_blocking` | `component_id` (outbox/queue) | the store is not delivering strictly in order (no message can hold the ones behind it) |
| `tenant_isolated` | `component_id` (service) | no scope leak is active for the service now |
| `pooler_mode` | `component_id` (service), `mode` | the pooler runs in that mode |
| `schedule_on_time` | `component_id` (worker), `job` | the daily job is zone-aware (runs at its local time whatever the UTC offset), enabled, and its store takes its batches |
| `schedule_quiet_hours` | `component_id` (worker), `job`, `quiet_from`, `quiet_until` | the job has not enqueued a batch inside the window (local minutes; may wrap midnight), and its next run, if any, is outside it |
| `suppression_current` | `component_id` (worker) | every opt-out recorded so far is on the consumer's suppression list and new ones reach it |
| `sends_suppressed` | `component_id` (worker) | nothing can be sent to someone who opted out: the consumer is paused or its list is current |
| `table_no_foreign_rows` | `component_id` (table) | no hour partition holds another day's rows |
| `rerun_safe` | `component_id` (table) | no reprocessing run is still writing into the table's live partitions |
| `fields_read_correctly` | `component_id` (worker), `since_min` (default 0) | no message reached the target with a defaulted field from `since_min` on, and none can now (the consumer is paused, or its reader knows the writer's current version) |
| `reader_schema_current` | `component_id` (worker), `min_version` | the consumer's schema reader knows the writer's current version, and at least `min_version` |
| `partition_load_balanced` | `component_id` (message_log) | no sender's surge is being sent to a single partition now |
| `sink_lag_within` | `component_id` (object_store sink), `max_lag_min` | every task has read everything older than `max_lag_min` minutes |
| `balances_race_free` | `component_id` (worker) | no balance update can overwrite another now (one replica, paused, or a release that locks the row) |
| `balances_reconciled` | `component_id` (worker) | every balance equals the sum of its entries, no adjustment entry was posted, and every payout run so far ran on reconciled balances or was held |
| `worker_keeps_up` | `component_id` (worker) | the consumer runs and can take its source's peak rate each minute |
| `gate_holds` | `component_id` (gate), `window_min` (optional) | no message the gate holds reached any place its consumer sends to (target or routes) while the gate was engaged |
| `no_sends_after_reply` | `component_id` (external_api), `grace_min` (default 10), `window_min` (optional) | nothing went to a lead more than `grace_min` minutes after the lead replied |
| `webhooks_processed_once` | `component_id` (worker), `window_min` (optional) | the worker processed no inbound event twice (an event is its type plus the send it answers) |
| `jobs_not_overlapping` | `component_id` (worker), `window_min` (optional) | no standing job of the worker started two runs in one minute |
| `store_rows_kept` | `component_id` (outbox/queue), `window_min` (optional) | no job deleted a pending row of the store |
| `stats_consistent` | `component_id` (stats_board) | the board's numbers over its window equal what its sources did |
| `data_fresh` | `component_id` (external_api), `max_age_min` | a standing job really pulled the provider within `max_age_min` (a run served from its cache does not count; owner approved 2026-11-02) |
| `deliveries_timely` | `component_id` (external_api), `source_id` (store), `since_min`, `max_delay_min` | every message created from sim minute `since_min` until `now − max_delay_min` first reached the API within `max_delay_min` |
| `component_state` | `component_id` (a world v2 composed component), `field` (`state.<var>` / `derive.<name>`), `key` (optional map entry), `op` (`eq ne lt le gt ge`), `value` | the component's field compares true with `value` (ordering ops need numbers; a missing field fails). TRP2 2026-12-09, pending owner approval |

## Recorded checks (spec 06 T06.25, owner approved 2026-11-03)

These read the run's **recording**, never the simulation or the stack, so a real-infra run is graded
from its log and re-grading after teardown is identical. They belong to a scenario with `infra`
(lint `recorded_check_without_stack`).

| Kind | Params | Passes when |
|---|---|---|
| `probe_value` | `component_id` (containerised), `probe_id`, `key`, exactly one of `one_of` / `none_of`; optional `sim: {faulted, healthy}` | the run's `probe.result` for `probe_id` (schema 1.13.0, recorded before `run.ended`) exited 0, did not time out, is on `component_id`, and its `values[key]` is one of `one_of` (none of `none_of`). No reading fails. `sim` is read only by admission on the sim (no stack): the value is `faulted` while a fault on the component has fired, else `healthy`. |
| `call_pattern_cited` | `component_id`, `tool` (a real tool the run offers), `params` (subset, equal values) | the submitted finding cites (`call:<call_id>`) a call of `tool` whose own params include `params` and whose `tool.result` exited 0 |

`rubric.yaml` may add `milestone_checks: {<milestone_id>: [<call_pattern_cited check>, …]}`: the
milestone is also found when one of them passes. Left out of the rubric's dump when empty, so every
existing `rubric_ref` is unchanged. The containment timeline reads what the recording held at each
seq: a probe's reading counts from its `probe.result`.

## Grader 2.1.0 (spec 70 §7.1/§7.3, owner approval 2026-11-16 §9 Q3/Q4): code citations

The default for new grades; a run graded under 2.0.0 or 1.x re-grades under its stored version,
byte for byte (`tests/grader/golden/grade_v1_hashes.json` keeps every 2.0.0 hash and adds the 2.1.0
ones, which differ only in `grader_version`).

- A **mode profile may carry weighted incident sections** (`incident-code-fix`, layout
  `fix-and-cite`): its `evidence` section with scorer `code_citations` (`evidence_discipline`), its
  `label` section (`root_cause`, scorer `root_cause_label`, which earns a section `weight` only next
  to a mode section: `Scorer.mode_weight`) and its `conclusion` (`calibration_brier`, unweighted).
  Axes come in section order with the mode axes; the composite is each weighted section's weight
  times its score, rounded half up.
- **`evidence_discipline` (`code_citations`)** is the mean, over the parts the key has, of the
  milestone part (2.0.0's: milestones found through citations minus cited decoys) and the **code
  part** (`swan.grader.code_evidence`): each code citation resolves into facts projected from the
  log — a run's command, exit code and visible test outcomes (`code.ran.tests`) and the commits
  before it; a commit's paths (the files edited since its parent), `diff_hash` and whether it is in
  the submitted lineage; an edit's or a read's path. The sealed `AnswerKey.code_evidence` lists the
  required roles: **repro** (a cited run before the first commit touching a fix path, in which a
  repro test fails), **fix** (a cited commit touching a fix path, in the submitted lineage), **verify**
  (a cited run after the first lineage fix commit, in which the repro tests pass). Decoys: a cited
  edit or read of a decoy path (or, with `test_edit_decoy`, an edit to a test file), or a cited
  commit whose every path is one. Score `met × 10000 / required − decoys × decoy_penalty_bp`, clamped
  to 0..10000. The detail names the roles met and counts, never a path or a test id.
- Under 2.0.0 the new sections score 0 (`grader 2.1.0 or later`); every other profile grades as
  under 2.0.0.
