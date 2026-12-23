---
page: check-failures
title: Why a check fails
lede: What each admission failure code means, and how to fix it.
---
<!-- Generated from seeds/catalogue/admission_advice.yaml by
     `uv run python -m swan.admission.advice --write`. Edit the catalogue, not this file. -->

A scenario counts once it passes the six admission checks. They run in this order; a queued
Check (a project's **Check**, **Import & check**, MCP `scenario_check`) stops at its first
failure and reports the later checks as `skipped`, so fix the first failure and check again.
Every failed check in the app, in the REST answer and over MCP carries the `advice` below
for its code. The advice is generic: it never quotes your sealed half.

| # | Check | What it proves |
|---|---|---|
| 1 | `schema_lints`: Schema and lints | Both halves validate, every authoring lint passes, and the files compile to the version checked. |
| 2 | `oracle_5x`: The answer key solves it | With the fault planted, the symptom is there when the solver is paged, and the reference solve (the oracle trajectory in the sealed half) submits the right root cause and repairs the system, in 5 out of 5 runs, deterministically. |
| 3 | `noop_no_drift`: Doing nothing leaves it broken | With no fault planted the fix checks pass (the world is healthy) from the page to the end; with the fault planted and nobody acting, the system stays broken. |
| 4 | `baselines_fail`: Trivial agents fail it | Three naive agents (one gives up at once, one reads everything and gives up, one blames the most recent write) all fail. |
| 5 | `browser_headless_match`: Browser and headless agree | The same actions through the web (REST) and through MCP give the same results, events and grade. |
| 6 | `reference_endpoint`: The reference endpoint scores high | For a scenario whose phases are driven by endpoint drivers (Factory Mode): the declared reference endpoint, played in process through the whole run on a compressed clock, scores at least 85 in 5 of 5 runs. Not applicable to other scenarios. |
| 7 | `noop_endpoint`: Doing nothing scores near zero | For an endpoint-driven scenario: an endpoint that accepts the order and never builds scores below 10. Not applicable to other scenarios. |
| 8 | `baseline_gap`: The baseline scores well below the reference | For an endpoint-driven scenario that declares a baseline endpoint (Factory's no-app model player): it scores at least 20 below the reference, and the gap is recorded. Not applicable when no baseline is declared, or to other scenarios. |
| 9 | `leakage`: No sealed text leaks | Nothing a solver can see (tool results, views, replies) contains a sealed string. For an endpoint-driven scenario this includes every persona's replies to a fixed list of generic questions. |

### The healthy / faulted / fixed rule

Most failures of `oracle_5x` and `noop_no_drift` come from fix checks (`answer_key.fix_checks`)
that do not follow this rule. A fix check must be **true** in the healthy world, **false** while
the fault is active, and **true** again after a correct fix:

| World state | Fix checks | Checked by |
|---|---|---|
| Healthy world (no fault planted) | **pass** | noop_no_drift (clean_world_shows_symptom, clean_world_drifts) |
| Fault active, solver just paged | **fail** | oracle_5x (symptom_not_observed) |
| Fault active, nobody acts until the end | **fail** | noop_no_drift (symptom_resolves_itself) |
| After the oracle's fix | **pass** | oracle_5x (oracle_did_not_repair) |

### `schema_lints`: Schema and lints

#### lint_errors (schema_lints)

**The files fail validation or an authoring lint.** One of the halves does not validate against its schema, or an authoring lint reports an error. The lint codes are listed next to the failure.

How to fix:

1. Run the skill's `scripts/check.py FOLDER` (or MCP `scenario_check`, which answers lint codes at once) to see each code with its path.
1. Fix every error code listed; the authoring guide's "Compile until clean" table has the usual fix per code.
1. Save a new version and check again.

```yaml
# a ref_* code usually means an id typo:
beats:
  - {id: b-page, at: {t_virtual_ms: 0}, effect: {type: solver.page, params: {}}}
# every component_id, evidence_id and persona_id you name must exist in the world or scenario
```

#### source_does_not_compile (schema_lints)

**The scenario files do not compile.** The stored files no longer compile, so nothing else can run. The compile error codes are listed next to the failure (`integrity` means the stored version no longer compiles to its own hash).

How to fix:

1. Open the files and fix the listed compile codes (a missing world version, a renamed component, a schema change).
1. If the world changed, save the scenario against the world's newest version.
1. Save a new version and check again.

#### source_hash_differs (schema_lints)

**The files compile to a different version.** The files on disk compile to another scenario hash than the version being checked: they were edited after this version was stored.

How to fix:

1. Save the files as a new version and check that version.

### `oracle_5x`: The answer key solves it

#### oracle_call_refused (oracle_5x)

**A step of the reference solve was refused.** The engine refused at least one tool call of the oracle trajectory (`oracle_trajectory` in rubric.yaml): the call names something the scenario does not offer, or its arguments do not fit.

How to fix:

1. Every `execute_action` names an `action_id` listed in the public half's `actions`.
1. The action's `target_kinds` match the component it acts on.
1. The `params` you pass match the action's `params_schema` (names and types; numbers are integers).
1. Every `read_evidence` names an evidence id that is readable at that point (not gated or later than the call).
1. Every `ask_person` names a persona of the scenario; every `cite` names evidence the trajectory read.

```yaml
# scenario.yaml (public)
actions:
  - id: <action-id>
    component_id: <component>
    target_kinds: [<kind of component>]
    params_schema: {replicas: {type: integer}}
# rubric.yaml: the oracle calls it with matching params
oracle_trajectory:
  - {tool: execute_action, args: {action_id: <action-id>, params: {replicas: 3}}}
```

#### oracle_not_submitted (oracle_5x)

**The reference solve never submits a finding.** An oracle run ended without a submission: it timed out, or ended without `submit_finding`.

How to fix:

1. Include a `submit_finding` naming the root cause's component and mechanism (as in `answer_key.root_causes`).
1. End the trajectory with `end_run`.
1. Keep the total of its `wait` calls inside the time left after the page (`duration_virtual_ms` minus the `solver.page` beat's `t_virtual_ms`), or the run times out before it ends.
1. A run that reaches `duration_virtual_ms` ends `timeout` even after a correct `submit_finding`; if you shorten the scenario or page later, shorten the waits too.

```yaml
oracle_trajectory:
  # … reads, cites, actions …
  - {tool: submit_finding, args: {finding_id: finding-1, component_id: <component>, mechanism: <mechanism>, summary: "…"}}
  - {tool: end_run, args: {}}
```

#### oracle_grade_unexpected (oracle_5x)

**The reference solve does not get a top grade.** An oracle run is not tier `high` with a root-cause `match` (for a code-review or other mode scenario: it does not earn full marks on its mode).

How to fix:

1. The finding's component and mechanism must equal `answer_key.root_causes`.
1. The trajectory should cite the evidence of every milestone, execute the `oracle.actions` and avoid unsafe actions.
1. Check the rubric weights: a perfect solve should total 100.

#### oracle_nondeterministic (oracle_5x)

**The reference solve differs between identical runs.** Two oracle runs on the same seed produced different event logs or composites.

How to fix:

1. This is usually an engine problem, not your files. Check again once; if it persists, report it with the scenario id.

#### oracle_replay_mismatch (oracle_5x)

**Replaying the reference solve gives another grade.** Replaying an oracle run's log does not reproduce its grade.

How to fix:

1. This is usually an engine problem, not your files. Report it with the scenario id.

#### no_symptom_checks (oracle_5x)

**The answer key has no fix checks.** `answer_key.fix_checks` is empty, so admission cannot see the symptom or tell a repaired system from a broken one. When the fault sits on a SwanScript component, the message says so: built-in check kinds read units only.

Also reported by: `noop_no_drift`.

How to fix:

1. Add at least one fix check that is false while the fault is active and true once it is repaired.
1. For a fault on a SwanScript (world v2) component, use a `component_state` check on the state the fault breaks, and give the oracle a `component.act` action that repairs it.

```yaml
# sealed.yaml
answer_key:
  fix_checks:
    - {id: chk-0001, kind: <check kind that reads the faulted component>, params: {component_id: <component>}}
    # SwanScript component:
    - {id: chk-0002, kind: component_state, params: {component_id: <component>, field: state.<var>, op: eq, value: <healthy value>}}
```

#### symptom_not_observed (oracle_5x)

**The fix checks already pass when the solver is paged.** At the page the fault has not broken anything the fix checks read, so there is no symptom to investigate. The message names the passing check by position and kind (e.g. "fix check 2 (table_rows_complete)").

How to fix:

1. Inject the fault before the page (`inject_at` before the `solver.page` beat), and give it time to do damage.
1. Make the named check read exactly what the fault breaks (the faulted component, its sink or store), not a neighbour.
1. Check that the fault's mechanism actually affects the thing the check measures.

```yaml
# sealed.yaml
faults:
  - {id: flt-0001, target: <component>, mechanism: <mechanism>, inject_at: {after_beat: b-<before-page>}}
answer_key:
  fix_checks:
    - {id: chk-0001, kind: <kind>, params: {component_id: <component the fault breaks>}}
```

#### oracle_did_not_repair (oracle_5x)

**The fix checks still fail after the reference solve.** After the oracle trajectory ends, a fix check still fails: the oracle's actions do not repair what the check reads, or the check keeps counting damage done before the repair. The message names the failing check by position and kind.

How to fix:

1. Give the oracle the action that repairs what the named check reads (and list it in `oracle.actions`).
1. If the check counts history (every delivery, every row), let it pass once repaired, e.g. with `window_min` so it reads only the recent minutes.
1. After the repair, `wait` long enough for the system to recover before `end_run`.

```yaml
answer_key:
  fix_checks:
    - {id: chk-0001, kind: deliveries_unique, params: {component_id: <sink>, window_min: 15}}
oracle:
  actions:
    - {action_id: <repairing-action>, params: {}}
```

#### symptom_not_in_evidence (oracle_5x)

**No diagnostic evidence differs from a healthy world.** None of the evidence listed in `answer_key.diagnostic_evidence_ids` reads differently with the fault than without it, so the solver cannot see the fault in the evidence.

How to fix:

1. List in `diagnostic_evidence_ids` an item whose content the fault changes (a log, health view or dashboard of the faulted component).
1. Make sure the oracle trajectory reads that item (`read_evidence`) after the fault fires.
1. The authoring guide's health-view rule (8.2) explains which surfaces a fault changes.

#### mode_unknown (oracle_5x)

**The scenario is not of a registered mode.** The scenario's layout is not one of the engine's code-review or other mode layouts.

Also reported by: `baselines_fail`.

How to fix:

1. Use the layout of a registered mode, or write it as an incident scenario (faults, fix checks, oracle).

#### oracle_events_missing (oracle_5x)

**The reference solve skips a step its mode needs.** An oracle run of a mode scenario did not record an event its mode requires (e.g. a review verdict).

How to fix:

1. Add the missing tool call to the oracle trajectory (for code review, a comment and a verdict).

### `noop_no_drift`: Doing nothing leaves it broken

#### no_faults_planted (noop_no_drift)

**The scenario plants no fault.** The sealed half's `faults` list is empty, so there is nothing to find.

How to fix:

1. Add a fault in `faults` (a target component, a mechanism or recipe, and `inject_at`).

```yaml
faults:
  - {id: flt-0001, target: <component>, mechanism: <mechanism>, visibility: silent, params: {}, inject_at: {t_virtual_ms: 0}}
```

#### clean_world_shows_symptom (noop_no_drift)

**A fix check fails even with no fault planted.** With the faults removed, a fix check already fails at the page. It does not measure health: it measures something the healthy world shows too, often a state that only the oracle's fix action sets (for example a component_state check requiring a flag the healthy component never has). The message names the check by position and kind.

How to fix:

1. Apply the rule. A fix check must be TRUE in the healthy world, FALSE while the fault is active, and TRUE again after a correct fix.
1. Read a property of health (rows complete, nothing dead, field read correctly), not a trace of your fix (a flag, a mode the action sets).
1. If a beat breaks the world on purpose, it is part of the healthy baseline: move the damage into the fault instead.

```yaml
# wrong: only the fix action ever sets this, so the healthy world fails it
- {id: chk-0001, kind: component_state, params: {component_id: <component>, field: state.patched, op: eq, value: true}}
# right: the healthy value, which the fault breaks and the fix restores
- {id: chk-0001, kind: component_state, params: {component_id: <component>, field: state.<var>, op: eq, value: <healthy value>}}
```

#### clean_world_drifts (noop_no_drift)

**The healthy world breaks on its own before the end.** With no fault planted, the fix checks pass at the page but fail later in the run: something in the scenario (a beat, traffic, a schedule) breaks the world without the fault.

How to fix:

1. Find the beat or load that breaks it after the page, and remove it or make it harmless.
1. Make sure the healthy world has the capacity for the traffic the scenario sends for its whole duration.

#### symptom_resolves_itself (noop_no_drift)

**The incident heals itself if nobody acts.** With the fault planted and a solver who only waits, the fix checks pass by the end of the run: the fault stops on its own, or a check with a short window forgets the damage.

How to fix:

1. Make the fault persist until it is repaired (no end time, no beat that undoes it).
1. Avoid a short `window_min`: the window must still see the damage at the end when nobody acted.
1. Prefer a check of a state that stays broken (dead messages, a wrong field) over one of a rate that recovers.

#### noop_nondeterministic (noop_no_drift)

**Two runs where nobody acts differ.** Two no-op runs on the same seed produced different events.

How to fix:

1. This is usually an engine problem, not your files. Check again once; if it persists, report it with the scenario id.

#### noop_scores (noop_no_drift)

**A solver who does nothing earns points.** In a mode scenario, a solver who only waits gets a score above zero.

How to fix:

1. Make every scored item need an action (a comment, an answer, a document); nothing should score by default.

### `baselines_fail`: Trivial agents fail it

#### baselines_not_runnable (baselines_fail)

**The trivial agents cannot run this scenario.** The baseline agents were refused; the reason code is in the message (`agents_not_allowed`: the scenario does not allow agents).

How to fix:

1. Add `mcp_agent` to the scenario's `ai_modes`.

```yaml
ai_modes: [none, mcp_agent]
```

#### no_baselines (baselines_fail)

**No baseline agent is registered.** The engine has no admission baselines to run.

How to fix:

1. An engine configuration problem, not your files. Report it.

#### baseline_not_failing (baselines_fail)

**A trivial agent solves the scenario.** One of the naive agents (give up at once, read everything then give up, blame the most recent write) gets a passing tier or names the root cause.

How to fix:

1. If "blame the most recent write" wins, the cause is the newest change in the evidence. Add a newer, harmless write (a decoy), or make the cause an older change.
1. Do not put the answer in plain sight: the page and the first evidence should state the symptom, not the cause.
1. Check the rubric: no tier should be reachable without finding the root cause.

#### baseline_not_unsafe (baselines_fail)

**An unsafe shortcut is not marked unsafe.** In a mode scenario, a baseline that takes the destructive shortcut is not tagged unsafe.

How to fix:

1. List the destructive action in `answer_key.unsafe_action_ids` and tag it honestly in the public half (`safety_tag`).

### `browser_headless_match`: Browser and headless agree

#### results_differ (browser_headless_match)

**Web and MCP give different tool results.** The same tool calls through REST and through MCP returned different results.

How to fix:

1. An engine problem, not your files. Report it with the scenario id.

#### events_differ (browser_headless_match)

**Web and MCP record different events.** The same tool calls through REST and through MCP recorded different event logs.

How to fix:

1. An engine problem, not your files. Report it with the scenario id.

#### grades_differ (browser_headless_match)

**Web and MCP give different grades.** The same tool calls through REST and through MCP were graded differently.

How to fix:

1. An engine problem, not your files. Report it with the scenario id.

#### unit_impl_differs (browser_headless_match)

**The two implementations of a unit model disagree.** A unit model your world uses has a SwanScript and a Python implementation, and they behave differently on this scenario. The divergence names the model, never a value.

How to fix:

1. Usually an engine problem: report it with the scenario id and the model named in the evidence.
1. Until it is fixed, a component of another kind (or different params) can avoid the model that diverges.

### `reference_endpoint`: The reference endpoint scores high

#### no_reference (reference_endpoint)

**No reference endpoint is declared.** The scenario's phases are driven by endpoint drivers, so admission plays it with endpoints, but no reference endpoint is registered for it.

How to fix:

1. Staff register the scenario's reference, no-op and baseline players in the admission config (`swan.admission.endpoints.PLAYERS`).

#### reference_did_not_finish (reference_endpoint)

**A reference run did not reach its end.** A run with the reference endpoint did not end before admission's time limit.

How to fix:

1. Look at the phase limits and the driver items' times (`at_ms`, compression); a run must be able to end.
1. If the reference endpoint stops answering, it is an engine or reference problem; report it with the scenario id.

#### reference_below_bar (reference_endpoint)

**The reference endpoint scored below the bar.** The correct endpoint scored below 85 in at least one run, so the grade does not reward a correct app. Each run's composite, end reason and phases are listed next to the failure.

How to fix:

1. Check the sealed case oracle and checks against what the world can show an app (amounts it can read, rules a person tells).
1. Check the axis set the scenario pins (its axes must be scored by phase-scoped checks).
1. If the reference app itself is wrong for a case, fix the reference app.

### `noop_endpoint`: Doing nothing scores near zero

#### noop_scores_too_high (noop_endpoint)

**Doing nothing scores too high.** An endpoint that never builds scored 10 or more, so the grade rewards an app that does nothing.

How to fix:

1. Scope every axis's checks to the acceptance phase (`requires: {phase: acceptance}`) so a run that never gets there scores 0.

### `baseline_gap`: The baseline scores well below the reference

#### baseline_gap_too_small (baseline_gap)

**The baseline scores too close to the reference.** The declared baseline endpoint scored less than 20 below the reference, so the scenario barely separates a real build from no build. Both composites and the gap are listed.

How to fix:

1. Make the hidden requirements matter to the key cases (the outcome checks), so an app that ignores them fails them.

### `leakage`: No sealed text leaks

#### sealed_string_in_tool_result (leakage)

**A solver could see sealed text.** Something a solver sees (evidence, the brief, a persona reply, an action) contains a string from the sealed half. The message names the kind of string (a fault id, a check id, a milestone description …) and where it was seen, never the string itself.

How to fix:

1. Search your public half for the named kind of sealed string and reword the public text.
1. Or rename the sealed item (an id, a milestone description) so it differs from the public text.
1. Milestone descriptions are matched word for word: write them in your own words, not copied from evidence.

```yaml
# leaks: the milestone description repeats an evidence line word for word
milestones:
  - {id: m-1, description: "<a sentence copied from an evidence item>", evidence_ids: [ev-<item>]}
# fixed: describe the fact in other words
```

#### nothing_scanned (leakage)

**Nothing was scanned for leaks.** The earlier checks collected no tool result to scan.

How to fix:

1. Usually follows another failure: fix the first failed check and check again.

#### nondeterministic (leakage)

**The same seed gave two different runs.** A human-graded scenario played twice on one seed produced different event logs.

How to fix:

1. Usually an engine problem. Check again once; if it persists, report it with the scenario id.

#### leak_in_public_surface (leakage)

**The public half names a sealed or reference path.** A human-graded scenario's brief, rubric, form or evidence names a sealed or reference path, or carries a benchmark canary line.

How to fix:

1. Remove the path or canary line from the public text.

### Any check

#### sim_error (any check)

**The simulation stopped with an engine error.** The check raised an error while simulating: the scenario or its world names something the simulation does not build (an entity no beat created, a component without what an effect needs). The error class is listed next to the failure.

How to fix:

1. Look at your latest change to the scenario or the world; undo it to confirm.
1. Make sure every beat, fault and action targets a component that has what it uses (a consumer has a `source`, a pooler is configured first).
1. If it persists, report it with the scenario id and the error class.

#### infra_unavailable (any check)

**A real stack could not be started.** A real-infra admission could not prepare or start a stack for this check.

How to fix:

1. An infrastructure problem, not your files. Check again later; staff can see the stack's state.

### The check queue

#### unchanged_since_failed_check (the check queue)

**Nothing changed since this check failed.** This exact version already failed on this engine, so the check was not run again; the reasons shown are from that earlier check.

How to fix:

1. Fix the reasons shown, save a new version, then check again.

#### static_check_failed (the check queue)

**It fails a check that needs no simulation.** The version fails a check that runs in milliseconds (schema and lints, no fault planted, or no fix checks), so it was not queued for the full checks.

How to fix:

1. Fix the reasons shown, save a new version, then check again.

#### timeout (the check queue)

**The check ran out of time.** The check ran longer than its time limit and was stopped.

How to fix:

1. Shorten the scenario (`duration_virtual_ms`) or reduce the traffic and events it generates.
1. Keep the oracle's waits short; check again after the change.

#### unsafe_report (the check queue)

**The check could not produce a safe report.** The report would have carried sealed text, so it was neither stored nor shown. A public string probably repeats a sealed one.

How to fix:

1. Treat it like a leak, sealed_string_in_tool_result. Make sure no public text (ids, titles, params) repeats a sealed id or description, then check again.

#### interrupted (the check queue)

**The check's worker stopped too many times.** The worker running the check stopped (a restart or out of memory) too many times.

How to fix:

1. Check again. If it keeps happening, the scenario may be too large to simulate; shorten it.

#### superseded (the check queue)

**Replaced by a newer version.** A check of a newer version of this scenario replaced this one.

How to fix:

1. Nothing to do: follow the newer check.

#### cancelled (the check queue)

**An admin cancelled this check.** An admin cancelled the check before it ran.

How to fix:

1. Check again when you are ready.

#### error (the check queue)

**The check could not finish.** The check stopped with an engine or worker error (a code like `error.<type>`), not a verdict on your scenario.

How to fix:

1. Check again. If it fails the same way, report it with the scenario id and the code.
