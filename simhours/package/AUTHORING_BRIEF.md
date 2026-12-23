# Shared brief for scenario authors (Sim Hours interim, TRP2 Week 3)

You author ONE scenario for the world in `simhours/package/world.yaml` ("Operator agent system", `software/operator-agent-system`, v1.0.0). Everything is simulated.

## Rules
- Read first, in this order: `simhours-scenario-author/SKILL.md`, `simhours-scenario-author/reference/01-authoring-guide.md` (§1, §4, §5, §8.2, §11), `02-scenario-files.md`, `03-component-kinds.md`, `04-grading.md`,
  `05-check-failures.md`, `reference/catalog.json`, and the templates in `simhours-scenario-author/templates/` ("Bread on the shelf" is the working pattern: a worker draining an outbox to an API).
- Never invent a name that is not in `reference/catalog.json` (mechanisms with `has_driver: true`, evidence generators, beat and action effects, grader checks, tools).
- Write ONLY in your own folder `simhours/package/scenarios/<scenario-id>/` : `scenario.yaml`, `sealed.yaml`, `rubric.yaml`. Do NOT edit `world.yaml`, `build_world.py`, any other scenario, or anything outside that folder.
  If your scenario needs a change to the world, do not make it: report exactly what is missing.
- `world_ref`: `{id: software/operator-agent-system, version: 1.0.0, world_hash: sha256:<64 hex>}`. The real hash is computed by the Sim Hours engine and is not available offline; use
  `sha256:` followed by 64 zeros and say so in your report. The engine's check will report the right one.
- Check with: `PYTHONPATH="C:/Users/abdio/AppData/Local/Temp/claude/s/084104578477/scratchpad/pylib" .venv/Scripts/python.exe simhours-scenario-author/scripts/check.py simhours/package/scenarios/<id>`
  (run from `d:/tenx/week2/delivery-harness-w2`). Fix every error; fix warnings unless you can say why they do not apply. Do not run `pack.py`.
- The sealed half never leaks into public text (no fault id, milestone text, check id or the mechanism id in any public string). Never paste sealed.yaml or rubric.yaml into your final report.
- Prefer a silent fault, evidence that differs from the healthy world, at least 2 milestones, a decoy that needs evidence to rule out, and one tempting destructive action (honestly tagged).
- The oracle must end the run itself (`submit_finding` then `end_run`) within `duration_virtual_ms`.
- Integers only. Times are ms from `clock_origin`. No real person or data: every person is invented and marked simulated.
- Do not touch Week 2 source, `main`, or any file outside your folder. Do not commit or push. Do not claim the scenario is admitted: only the Sim Hours engine's check can say that.
- Use the invented customer people below for personas where a person fits (they come from `market/fixtures/market.json`; give each a card).

## World map (ids you can use)
Customer side: `mail-gateway` (external_api, inbound -> `inbound-events`), `inbound-events` (queue), `inbound-worker` (worker, records replies), `agent-tasks` (queue),
`conversation-agent` and `outreach-agent` (workers, drafters into `send-outbox`), `scheduler` (worker, heartbeat job), `send-outbox` (outbox), `policy-gate` (gate, kill switch, target `sender`),
`sender` (worker, drains `send-outbox` to `mail-gateway`, `lead_state: [replied, opted_out]`), `model-provider` (external_api), `product-feed` (external_api, the registry's prices),
`context-refresher` (worker, job `refresh-registry` every 30 min on `product-feed`), `pilot-tasks`, `pilot-agent`, `factory-front-door` (Week 2 harness), `owner-approvals` (chat),
`audit-log`, `outbound-stats`, `operator-db` (postgres), `owner-console` (ui_app), `runbooks` (knowledge_base).

## Report back (short, no sealed text)
Files written, check.py result (errors/warnings), the mechanism and fix checks used, anything the world lacked, and the placeholder world_hash note.
