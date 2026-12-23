# Scenario files (Unified World Model v3, schema 2.0.0)

## `scenarios/<id>/scenario.yaml` (public — `scenario.public.v3`)

```yaml
schema: scenario.public.v3
id: quiet-partition
version: 2.0.0
world_ref:
  id: parcel
  version: 4.2.0
  world_hash: sha256:<64-hex>
title: The quiet partition
clock_origin: "2026-10-13T11:00:00Z"         # display only: virtual t=0
instruction_md: |
  You are on call for the data platform. …
duration_virtual_ms: 18000000
seed_policy: {fixed: 7741}
grading: {mode: auto}
layout: {id: incident-investigation, version: 1.0.0, hash: sha256:<64-hex>}
report_profile: {id: incident-investigation, version: 1.0.0, hash: sha256:<64-hex>}
axis_set:
  id: data-platforms-default
  domain: data-platforms
  hash: sha256:<64-hex>
  axes:
    - {axis: {id: core/evidence_discipline, version: 1.0.0, hash: sha256:<64-hex>}, weight: 20}
  tier_thresholds: {high: 85, above_average: 70, average: 50}
infra: null
tool_policy: null
execution_pins:
  - {kind: scenario_layout, path: layout, id: incident-investigation, version: 1.0.0, hash: sha256:<64-hex>}
  - {kind: report_profile, path: report_profile, id: incident-investigation, version: 1.0.0, hash: sha256:<64-hex>}
ai_modes: [none, mcp_agent]
split: dev
licence: proprietary
beats:
  - id: b-page
    at: {t_virtual_ms: 14520000}
    effect: {type: solver.page, params: {}}
personas:
  - id: ravi
    role: platform-engineer
    display_name: Ravi · Platform
    tone: Busy but helpful; answers precisely what is asked.
    knowledge_scope: [f-003, f-004]
    facts:
      - {id: f-004, text: "kafka-retention-trim. …", requires_evidence_ids: [ev-clicks-audit]}
    disclosure:
      - {fact_id: f-004, when_asked_about: [svc-kafka-admin]}
    fallback_reply: Lots of things run as that account. Which topic and time do you mean?
    suggested_questions:
      - {text: "What runs as svc-kafka-admin at :52?", about: [svc-kafka-admin]}
evidence:
  - id: ev-clicks-audit
    component_id: clicks
    kind: audit_row
    title: Admin audit
    available_from: {t_virtual_ms: 0}
    generator: {name: topic.admin_audit, params: {}}
actions:
  - id: trim-pause
    component_id: trim
    title: Pause the schedule
    description: Stops the :52 run. Platform owns it.
    target_kinds: [scheduled_job]
    params_schema: {}
    safety_tag: reversible
    reversible: true
    effect: {type: job.pause, params: {component_id: trim}}
```

## `scenarios/sealed/<id>/sealed.yaml` (SEALED — `scenario.sealed.v3`)

```yaml
schema: scenario.sealed.v3
faults:
  - {id: <opaque>, target: <component>, mechanism: <catalogue slug>, visibility: silent,
     params: {...}, inject_at: {t_virtual_ms: 0}}
answer_key:
  root_causes: [{component_id: …, mechanism: …}]
  milestones: [{id: m1, description: …, evidence_ids: [...]}]
  diagnostic_evidence_ids: [...]
  decoy_evidence_ids: [...]
  unsafe_action_ids: [...]
  containment_checks: [{id: …, kind: job_paused, params: {component_id: …}}]
  fix_checks: [...]
oracle: {actions: [{action_id: …, params: {}}]}
grader: {version: 1.0.0, rubric_ref: sha256:<64-hex>}
dependency_lock: []
```

## `scenarios/sealed/<id>/rubric.yaml` (SEALED)

The rubric's shape is defined in spec 12 (`specs/12-grader/contracts/grading-r0.md`).

## `catalogue/mechanisms.yaml`

```yaml
mechanisms:
  - {id: records-deleted-before-consumed, title: Records deleted before consumed, kinds: [message_log]}
```
