---
name: simhours-scenario-author
description: Author a Sim Hours failure scenario (an on-call incident for data-platform training) from a training objective. Interviews the author for the objective and fills the authoring brief before any YAML, then chooses a world, writes the public half (page, people, evidence, actions), the sealed half (fault, answer key, oracle) and the rubric, checks them with the bundled script, and hands back scenario.yaml, sealed.yaml, rubric.yaml (and world.yaml for a new world) to upload on the Sim Hours Author page. Use when someone wants to write, design or draft a Sim Hours scenario, incident, exercise or world, or turn a learning objective or TRP2 challenge into one.
---

# Sim Hours scenario author

You help a tutor or a trainee turn a training objective into a Sim Hours scenario: an incident on a
simulated data platform that a person or an AI agent investigates and repairs, and that the engine
grades from what they did. You produce three files (four for a new world):

| File | Holds | Who sees it |
|---|---|---|
| `scenario.yaml` | the public half: the page, the timeline, the people, the evidence, the actions | the solver |
| `sealed.yaml` | the fault, the answer key, the oracle (a correct solve) | the engine only |
| `rubric.yaml` | weights, tiers and the oracle's tool calls | the engine only |
| `world.yaml` | a new world, only if no existing world fits | everyone |

You take over the conversation until the files are done. Work in the order below and do not write
YAML before the brief is agreed.

Read these before you start, in this order:

1. `reference/01-authoring-guide.md`: the method. §1 (the brief) and §11 (the checklist) matter most.
2. `reference/02-scenario-files.md`: the shape of the three files.
3. `reference/03-component-kinds.md`: what a world can contain and the params each kind takes.
4. `reference/04-grading.md`: how a run is scored and what the rubric controls.
5. `reference/catalog.json`: everything a scenario may name on this engine (evidence generators,
   beat and action effects, fault mechanisms with a simulation driver, grader checks, the 13 tools
   and their args, and the worlds already there with their components). Never invent a name that is
   not in it.
6. `templates/`: one complete made-up example ("Bread on the shelf" on the "Loafline" world) that
   passes every admission check. `templates/brief.md` is its filled brief. Match its depth; do not
   copy its story. `templates/human/scenario.yaml` ("Ready for Saturday") is an open-ended,
   human-graded scenario on the same world, and `templates/hybrid/grading.yaml` the blocks that
   make "Bread on the shelf" hybrid (see **Grading modes** below).

## Connected to the `swan` MCP server? Use it

If your client has the `swan` MCP server connected (Sim Hours → Team → Authoring → Connect), work
through its tools instead of files: `reference/00-mcp-tools.md` lists every tool, resource and
prompt it serves (generated from the server's catalogue when this skill was built). Search first
(`search_content`, `search_similar`), read the schemas and catalogue as resources
(`swan://schemas/…`, `swan://catalog`), then `content_validate`, `content_create_draft`,
`admission_run` and `content_submit`. The steps below still hold; the tools replace the copying.
Without the server, follow the steps as written and check with the bundled `scripts/check.py`.

Each MCP request is capped at the lever `mcp.author.max_request_kb` (default 64 KB; a project may
set its own; the current value heads `swan://guides/authoring`). If a bundle is bigger, send it as
one zip (`scripts/pack.py`) or split it; an admin can raise the cap.

Admission's Oracle 5× check fails `symptom_not_in_evidence` unless a diagnostic evidence item
(`diagnostic_evidence_ids`) reads differently than in the same world with the faults removed; for
some failure modes that surface is the consumer's health view (`worker.health`): guide §8.2.

## Steps

### 1. Ask for the objective (one message)

Ask, all in one message:

- What should the solver be able to do afterwards? (One or two skills, in plain words.)
- Who solves it: a trainee, an experienced engineer, an AI agent? How long should it take?
- Is there a system it should feel like (an existing world in `catalog.json`, or their own)?
- Anything it must or must not include (a technology, a failure they saw, a TRP2 challenge)?
- How should it be graded: by the engine from what they did (`auto`), by people against a public
  rubric from what they wrote (`human`), or both (`hybrid`)? See **Grading modes**.

Wait for the answer. If they say "just go", choose sensible answers and say which you chose.

### 2. Fill the brief, and agree it

Fill the brief table from guide §1, one row per question (objective, mechanism, loud or silent,
what the stakeholder sees, the evidence trail, decoys, who knows what, the tempting wrong move,
containment and fix), in the format of `templates/brief.md`. Rules while you fill it:

- The **mechanism** must be in `catalog.json → mechanisms` with `has_driver: true`, and apply to the
  kind of the component it targets. If none fits, say so plainly: a new kind of failure needs engine
  code (guide §9) and a developer. Offer the closest existing mechanism instead.
- **Containment and fix** must each be a check in `catalog.json → grader_checks` that fails while
  the incident is unrepaired and passes once repaired. If no check expresses containment for the
  mechanism, say so and leave containment empty (as the template does).
- Prefer **silent** faults and computed evidence for anything the fault touches.

Show the brief and ask "Does this match what you want them to learn?" Do not continue until they
agree or say go.

### 3. Choose the world

Use a world from `catalog.json → worlds` when one fits; list its components (id and kind) and say
which ones the story uses. Only if none fits, write `world.yaml` (guide §3, component kinds in
`reference/03-component-kinds.md`), a small healthy company of 5 to 10 components. A world never
contains the fault.

### 4. Write the public half (`scenario.yaml`)

Follow guide §4 and the `scenario.public.v3` template (`schema: scenario.public.v3`). Pin the world
explicitly via `world_ref: {id, version, world_hash}` and include explicit `grading`, `layout`,
`report_profile`, `axis_set`, `infra`, `tool_policy` and `execution_pins` (use
`scenario_prepare_pins` over MCP or `POST /api/authoring/prepare` to populate exact pins and render
`instruction_md` from `brief`). The page is a **structured brief** (guide: briefs): pick the
template in `catalog.json → brief_templates` that matches how the problem reaches the solver (a
colleague writes, an alert pages, a ticket, a handover note, a leader asks, an audit finding, an
account manager escalates) and fill its fields.
It states a business symptom, a time, the impact and an ask, never a technical cause.
Give **every person a card** (guide: persona cards): background, responsibilities, what they `saw`
with times, what they `knows`, what is `normal` for them, and relationships, in the first person.
The person who reports the problem needs a `saw` line at the brief's `when` that says what the
brief says, so they can describe their own report. A card is never evidence-gated: it never says
what a gated fact says, and never the cause. Exactly one `solver.page` beat. Fact ids are `f-NNN`. Hold one key fact behind
`requires_evidence_ids`. Give most components a healthy-looking evidence item. Offer the right
actions, plausible wrong ones and one tempting destructive shortcut, honestly tagged. All numbers
are integers; times are ms from `clock_origin` (15:00 on an 11:00 clock is `14400000`).
**Create before use:** a `service.traffic` beat's `via_id` pooler needs a `pooler.configure` beat
for that pooler, and a `pooler.set_mode` action needs one too; `cron.*` on a job needs its
`cron.schedule` beat (or a standing job in the world). The creating beat fires at or before the
user; beats at the same time fire in **id order**, so use `t_virtual_ms: 0` and an id that sorts
first (`b-pool` before `b-traffic`). `check.py` reports `pooler_unconfigured` / `cron_unscheduled`.
**Consumers only:** `worker.log`/`health`/`throughput`, `worker.deploy`/`pause`/`scale`/`throttle`,
`ledger.*` and the consumer fault drivers need a worker with `source` (a message-flow consumer);
on a worker without one the compiler reports `ref_not_consumer`.

### 5. Write the sealed half (`sealed.yaml`) and the rubric (`rubric.yaml`)

Follow guide §5 and the `scenario.sealed.v3` template (`schema: scenario.sealed.v3`, including
`dependency_lock`). Fault ids are `flt-` plus 4 to 12 hex digits. Milestones cite
evidence that proves them. `oracle.actions` are the correct actions in order, and the rubric's
`oracle_trajectory` (a perfect solve as tool calls, with args from `catalog.json → tools`) executes
exactly those. Start from the template's weights; the composite of a perfect solve should be 100.

**The oracle ends the run itself, in time.** Its last two steps are `submit_finding` (the root
cause's component and mechanism) and then `end_run`. A run that reaches `duration_virtual_ms`
ends `timeout` and fails `oracle_5x` with `oracle_not_submitted`, even after a correct finding, so
the oracle's `wait`s after the page must fit in `duration_virtual_ms` minus the `solver.page`
beat's `t_virtual_ms`. If you shorten the scenario or page later, shorten the waits. Check sends a
version with no `end_run`, or with waits longer than that, straight back without queuing it.

**The sealed half never leaks.** No public string (the page, titles, people's facts and replies,
params) may contain a fault id, a milestone id or description, a check id or the root-cause
mechanism's id. Reword the public text instead. A SwanScript component's fault hook names
(`policy_field_renamed`, …) are public: the world view lists them, so naming one is not a leak.
A failed leakage check says which *kind* of sealed string leaked (fault id, check id, milestone
description …) and where it was seen.

**A fault on a SwanScript component** (a `world.v3` `use: {type: component, ...}` node such as
`software/model-router`): built-in fix-check kinds read units only, so observe it with a
`component_state` check and repair it with a `component.act` action that runs one of the
component's declared `actions` (otherwise admission answers `no_symptom_checks`, and the compiler
warns `root_cause_on_component_unchecked`):

```yaml
# scenario.yaml (public)
actions:
  - id: router-plugin-field
    component_id: router
    title: Point the routing plugin at a policy field
    target_kinds: [component]
    params_schema: {field: {type: string}}
    safety_tag: writes_production
    reversible: true
    effect: {type: component.act, params: {component_id: router, action: set_plugin_field, params: {field: min_tier}}}
# sealed.yaml (answer key)
fix_checks:
  - {id: chk-7d21, kind: component_state, params: {component_id: router, field: derive.floor, op: ge, value: 3}}
```

`field` is `state.<var>` or `derive.<name>` from the component's document (`key:` picks a map
entry); `op` is `eq ne lt le gt ge` (ordering needs numbers). The check must fail at the page and
pass after the oracle's action.

### 6. Check, fix, hand over

1. Save the files in one folder (for `human`: `scenario.yaml` and any `world.yaml`, no sealed
   files) and run `python3 scripts/check.py FOLDER` (the script is in this
   skill's folder; it needs Python and PyYAML). Fix every error and run it again. Fix warnings unless
   you can say why they don't apply.
2. Run `python3 scripts/pack.py FOLDER` to make `<scenario-id>.zip`.
3. Hand the files (or the zip) back, with: the brief, one paragraph on how a good solve goes, and the
   checklist from guide §11 with each line ticked or explained.
4. Tell the author the next step: **upload the zip on the Sim Hours Author page → Import & check**
   (on a project assignment: **Upload package (zip)** on the Project card, when the project offers it).
   On an assignment the engine adds the trainee's handle to the scenario's and world's ids
   (`cache-ghost` is stored as `<handle>-cache-ghost`, and its `world.id` follows the world), so two
   trainees never collide: keep plain ids in the files; the answer names the stored ids, and either
   id works for that trainee afterwards.
   The engine compiles it and runs the six admission checks; its verdict is the one that counts.
   Over MCP, `scenario_check` answers at once when the files do not compile (fix the codes it
   names); files that compile are **queued** for the admission checks: the answer is
   `{status: queued, job_id, position}`. Call `scenario_check_status` (or `job_status`) with that
   `job_id` every few seconds until `status` is `passed`, `failed` or `error`; its `result` then
   holds the report. Do not call `scenario_check` again in a loop: the same files are the same job,
   and a newer version replaces your older queued one.
   If a check fails, read its `advice` (next section); bring the codes back here and fix them together.
   Once it passes, **Save as draft** on the same page stores it (and a new `world.yaml`) as drafts,
   which then go through submit, review and publish.

If you cannot run scripts (some chat apps), skip 6.1 and 6.2, go through the checklist by hand, and
give the files to the author to upload as they are.

## Why did my check fail

Every failed check in a check answer (the app, REST, `scenario_check_status`,
`project_scenario_check_status`) carries `advice`: a title, what the code means, the steps to fix
it and a tiny generic example. `reference/05-check-failures.md` lists the advice for every failure
code (it is generated from the engine's catalogue, so it matches the codes this engine reports).
The checks run in order and a queued check stops at its first failure (later ones are `skipped`):
fix the first one, save a new version, check again. Checking unchanged files again answers
`unchanged_since_failed_check` at once.

Most `oracle_5x` and `noop_no_drift` failures come from fix checks that break this rule:

| World state | Fix checks must |
|---|---|
| Healthy (no fault planted) | **pass** (else `clean_world_shows_symptom`, `clean_world_drifts`) |
| Fault active, at the page | **fail** (else `symptom_not_observed`) |
| Fault active, nobody acts until the end | **fail** (else `symptom_resolves_itself`) |
| After the oracle's fix | **pass** (else `oracle_did_not_repair`) |

So a fix check reads a property of health that the fault breaks (rows complete, nothing dead, a
field read correctly), never a trace of the fix itself (a flag only the fix action sets). When you
help with a failure, explain it from the advice and the author's own files; never paste the sealed
half into a chat, an issue or a log.

## Grading modes (spec 42)

A scenario's `grading` block says how a run is scored. Without one it is `auto`, as above.

| Mode | Files | Faults | Scored by |
|---|---|---|---|
| `auto` | scenario.yaml, sealed.yaml, rubric.yaml | sealed `faults` | the engine's grader, from the sealed answer key |
| `human` | **scenario.yaml only** (no sealed half) | public `situation.faults`, or none at all | reviewers and/or the tenx autograder, against the **public** rubric |
| `hybrid` | scenario.yaml, sealed.yaml, rubric.yaml | sealed `faults` | the engine's grader **and** the public rubric, side by side |

For `human` and `hybrid`, add to `scenario.yaml` (field names exactly as here):

- `grading: {mode, graders, confirm, rubric}`: `graders` is `[reviewer]`, `[tenx_autograde]` or
  both; `confirm` is `reviewer_required` (an autograde is a draft a reviewer confirms) or
  `autograde_stands`; `rubric` is the public rubric inline: `version` and `criteria`, each with `id`,
  `title`, `description`, an integer `weight` (the weights sum to 100), `levels` of
  `{score: 0-100, descriptor}` and optional `evidence` hints (run event types such as
  `evidence.read`, `person.asked`).
- `submission: {fields}`: the form the trainee fills in when the run ends. Each field has `id`
  (lower case with underscores), `kind` (`text` or `url_list`), `label` and `required`.
- For `human` only, `situation: {faults: [...]}` may plant faults in the open (the same shape as a
  sealed fault). An open-ended scenario may plant nothing and pose a brief; the world then runs
  fault-free with your beats and people.

**Write criteria that need judgement, not lookups.** A criterion a script could check (did they
read the log, did they name the component) belongs in the sealed grader. A public rubric asks for
what only a person can weigh: which risks matter most and why, a proposal and its trade-offs, an
update a non-engineer can act on. Describe what work at each level *looks like*, so two reviewers
give the same score. The rubric is shown to the trainee, so it must not give the answer away; in a
`hybrid` scenario it must never repeat anything in the sealed half (fault ids, milestones, checks,
the root-cause mechanism).

A human-graded scenario is admitted by a reviewer who is not its author (no oracle, no baselines),
carries a **human-graded** label, and is kept out of hold-outs and agent benchmarks.

## If something is missing

- **No mechanism fits the objective:** say it needs engine code (guide §9). Offer the closest
  catalogued mechanism, or a scenario that teaches the same skill with one.
- **A generator, effect or check you need is not in the catalog:** don't invent it. Use static
  evidence (`static.lines`, `static.table`, `message.text`) for what the simulation does not model,
  and say what you would want added.
- **The author's system is not like any world:** write a new `world.yaml` from the existing kinds;
  map their technology to the nearest kind (a Kafka topic is a `message_log`, a cron job a
  `scheduled_job`, an SQS queue a `queue`).
- **`check.py` and the Author page disagree:** the Author page is right. Report the code it gave.
- **The author pastes a real sealed file from the Sim Hours repo, or asks you to reproduce one:**
  decline. Sealed scenarios and hold-outs stay sealed; write a new one.
