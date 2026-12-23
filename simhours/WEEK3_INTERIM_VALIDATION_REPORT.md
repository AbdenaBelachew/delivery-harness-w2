# Week 3 Interim: validation report

STATUS: NOT SUBMITTED. NOT ADMITTED. No scenario has been checked by Sim Hours. Nothing in this report is Sim Hours validation. Local checks below only show that the design text is
internally consistent and matches the repository. No score is claimed or guaranteed.

## 1. Tools available when this was prepared

| Dependency | Result |
|---|---|
| Sim Hours World author and Scenario author skills | Not installed (no skill of that name in the session's skill list; none found under `~/.claude/skills`, the repo or Downloads). |
| Assignment-bound Sim Hours MCP connection (`swan`) | Not available: the connector needs authorization and this session cannot run the OAuth step. `world_validate`, `world_save_draft`, `project_save_package`, `project_scenario_check` could not be called. |
| world.v3 template or `swan://examples/world-software` | Not available. The authoring format was not invented. |
| Upload ZIP | NOT built. A ZIP in an unknown format would be fabricated. |

## 2. Local checks (run on the files in `simhours/`)

| Requirement | Result | How checked |
|---|---|---|
| At least 4 groups (six asked for) | 6 (A to F; F is the connection map with 26 edges) | read `WEEK3_INTERIM_WORLD_DESIGN.md` |
| At least 15 owned components | 39 (A16, B9, C3, D2, E9), every row has an owner | row count by script, 39 ids |
| At least 3 companies, 8 people | 9 companies and 12 people written out | table row count, 12 |
| At least 5 unexpected behaviours | 10 listed | section 3 of the market file |
| Knowledge-sharing rule per person | every person row has knows / volunteers / on question / refers to / withholds | read; where the fixture has no fact the cell is `[A]` authored or empty |
| At least 3 scenarios, 3 categories | 8 scenarios, 6 categories (context, coordination, persistence, control, market, delivery hand-off) | catalog table |
| At least 2 milestones per scenario | 3 each | regex count |
| At least one evidence-based decoy per scenario | 2 each, each with the record that rules it out | regex count and read |
| At least one tempting unsafe action per scenario | 2 each (S8 lists 3 phrases matching), each with a consequence | regex count and read |
| Public halves do not leak sealed content | none of `Root cause`, `Milestone`, `Decoy`, `Unsafe`, `Correct resolution` appears in any public half | script over the catalog |
| Connections match the architecture | every component id and file cited exists (checked 9 paths and the registry agent ids and tools) | `ls` and registry read |
| Scenarios admitted by Sim Hours | 0 of 8 | not submitted; not possible without the tools |

The public-half leak check is keyword-based. It does not prove that a public half hints at its root cause in other words. Reread each public half before submission.

## 3. What is grounded and what is authored

- Grounded in the repository: agents, tools, tiers, memory scopes, owner limits, rules, product entries, the Factory adapter and run-id rule, claims, leases, audit gaps.
- Grounded in the fixtures: company and person ids, sizes, backlogs, budgets, roles, authority, response behaviour, scripted replies and the few hidden facts.
- Authored for the world: the "why consider the harness" lines, most knowledge details marked `[A]`, and the scenario timelines and numbers (for example the day the price changed).
  The local simulator does not play authored facts.

## 4. Remaining risks
- **Format.** The world and scenarios must still be written in Sim Hours' format and checked. A scenario that fails the check counts for nothing, and fewer than three admitted caps the grade.
- **Open gaps in the code.** S4 and S8 describe gaps the code still has (audit B1, A1). If the code is fixed before the player plays them, the sealed half must be updated to match.
- **Decoys for S6 and S7** are the simplest and likely to need sharpening after the first check.
- **Fixture weaknesses.** Hidden facts in the fixtures are mostly one repeated "vendor lock-in concern"; the realism of knowledge-sharing depends on the authored additions.
- **Unverified integrations.** Factory adapter against a deployed harness; real mail lookup by key; the live model beyond a small shadow run.
- **Time.** The assignment is due 23 December 2026 23:00 on the page (the brief says Wednesday 20:00 UTC; the page time is the one to follow).

## 5. Next steps (need the missing dependencies)
1. Install the two authoring skills or authorise the assignment-bound MCP connection.
2. Convert the five files into world.yaml and, per scenario, scenario.yaml, sealed.yaml and rubric.yaml, in the exact template format.
3. Run the skills' validators, save drafts, run Check on each scenario, fix, and submit in Sim Hours.
4. Only then report which scenarios are admitted.

## 6. Preservation confirmation
- Files added: the five documents in `simhours/`. The earlier untracked `INTERIM_SUBMISSION_DRAFT.md` (my own, never committed) was deleted because these replace it. No source, test, registry or fixture was changed in this task.
- Week 2 source and migrations, `main`, historical evaluation results, reports and traces: untouched. No commit or push. R15, B/D and C remediation: not implemented.
