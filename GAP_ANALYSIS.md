# GAP ANALYSIS
Official rubric categories are not available locally, so rows use the categories named in the master prompt (section 21).
Fill exact rubric wording when the final document is supplied.

| Category | Required | Existing | Missing | Risk | Improvement | Verification | Expected evidence |
|---|---|---|---|---|---|---|---|
| Friday: Outcomes & safety | Correct, policy-safe handling of live traffic | none | all | High | Deterministic rules from mold, approval gating | Sim Hours run + checks | deliveries/, check results |
| Friday: Discovery | Useful questions via world tools, traceable mold | none | all | High | Discovery engine, 60-question cap | conversation logs | conversations/ |
| Friday: Live operation | Dedup, retries, approvals, change w/o downtime | none | all | High | Idempotency tables, blue-green | concurrency tests | deliveries/, RELEASES.md |
| Friday: Explanation | Clear account of decisions | none | all | Med | DESIGN/CLAIMS | review | DESIGN.md, CLAIMS.md |
| Sandbox: Runs on its own / built inside | amd64 image, $PORT, env vars | Dockerfile (unbuilt) | build, run | High | Build + sandbox test | docker run | build log |
| Sandbox: Outcomes, live op, cost | Budget respected, commits pushed | config only | all | High | Budget guard, git push | ledger sums | RESULTS.md |
| Code: molds/conversations/defaults | Every mold backed by conversation | none | all | High | Mold schema | audit script | conversations/ |
| Code: ledger & releases | Commits match ledger, sums add up | schema draft | all | High | Ledger writer + validator | validator script | ledger/ |
| Code: independent checks & mutation | Isolated checks cover every rule | none | all | High | Separate repo/service | planted-bug record | checks repo |
| Code: claims & weaknesses | Evidence per claim | stub | all | Med | CLAIMS.md | review | CLAIMS.md |
