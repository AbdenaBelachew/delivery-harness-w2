# MASTER DEVELOPMENT PROMPT
# TRP2 WEEK 2 – THE VERIFIED DELIVERY HARNESS

## 1. ROLE AND MISSION

Act as a Principal Software Architect, Senior Backend Engineer, AI Agent Orchestration Engineer, DevOps Engineer, Security Engineer, QA Automation Engineer, and Technical Auditor.

Your mission is to inspect, improve, complete, test, and prepare my existing Week 2 Verified Delivery Harness project for all three final submissions.

This is not a simple application development task.

Build a complete autonomous software delivery system that can:

1. Receive an order from an unknown client.
2. Discover the client's actual business requirements.
3. Ask the client's people questions through Sim Hours world tools.
4. Convert discovered requirements into a structured, versioned product mold.
5. Create and manage a separate repository for each product.
6. Orchestrate coding agents to build the requested application.
7. Generate independent verification checks.
8. Keep verification checks inaccessible to coding agents.
9. Execute a release gate before deployment.
10. Deploy and operate the application.
11. Receive and process live traffic.
12. Handle duplicate requests, retries, service failures, and approvals.
13. Accept and deploy change orders without interrupting live traffic.
14. Record complete audit trails, costs, commits, releases, and delivery results.
15. Run independently inside the Sim Hours sandbox.

The objective is to achieve the highest possible score under the official Week 2 rubrics, targeting 5/5 in every applicable category.

Do not optimize merely for passing a contract check or completing one successful demonstration. Optimize for correctness, reliability, security, reproducibility, traceability, cost efficiency, and demonstrable evidence.

---

## 2. AUTHORITATIVE PROJECT DOCUMENTS

Use these three documents as the primary specification:

1. `TRP2 Week 2: The Verified Delivery Harness (brief)`
2. `TRP2 Week 2 Interim: The Halden Trail Run`
3. `TRP2 Week 2 Final: Friday run, sandbox run and code submissions and rubrics`

Read all three documents completely before making architectural decisions.

Important instructions:

- The official documents are the source of truth.
- Preserve the terminology used by Sim Hours.
- Implement Factory contract v1 exactly as specified.
- Do not invent undocumented Sim Hours endpoints, services, event types, or tool parameters.
- Where the documents do not specify implementation details, make a sensible engineering decision and document it.
- Clearly distinguish documented requirements from implementation assumptions.
- Do not silently ignore requirements that are difficult to implement.

---

## 3. FIRST PHASE: COMPLETE PROJECT AUDIT

Before modifying code, perform a complete audit of the existing repository.

Do not immediately rewrite the project.

### 3.1 Inspect the repository

Examine:

- Directory structure.
- Backend application.
- Frontend, if present.
- API routes.
- MCP server implementation.
- Factory contract implementation.
- Database schema and migrations.
- Agent orchestration.
- Model integrations.
- Coding agent integrations.
- Product repository management.
- Build and deployment mechanisms.
- Verification and testing infrastructure.
- Docker configuration.
- Environment configuration.
- Logging and observability.
- Existing documentation.
- Existing Sim Hours integration.

### 3.2 Identify implementation status

For every major requirement, classify it as:

- **COMPLETE:** Implemented and verified.
- **PARTIAL:** Implemented but incomplete.
- **MISSING:** Not implemented.
- **BROKEN:** Implemented but failing.
- **UNVERIFIED:** Cannot establish correctness from current evidence.

### 3.3 Create audit documentation

Create:

- `AUDIT.md`
- `IMPLEMENTATION_STATUS.md`
- `GAP_ANALYSIS.md`
- `DEVELOPMENT_PLAN.md`

`GAP_ANALYSIS.md` must map every official rubric category to:

- Required functionality.
- Existing implementation.
- Missing functionality.
- Risk.
- Required improvement.
- Verification method.
- Expected evidence.

### 3.4 Preservation rule

Preserve all existing working functionality.

Do not delete working modules simply because you prefer another architecture.

Only refactor when there is a clear technical reason. Explain significant architectural changes.

---

## 4. TARGET SYSTEM ARCHITECTURE

Develop the system as a modular autonomous software factory.

The architecture should contain the following logical components.

### 4.1 Factory Front Door

The Factory Front Door is the central entry point for Sim Hours.

It must expose the exact Factory contract v1 tools:

- `describe`
- `submit_order`
- `order_status`
- `deliver`

Responsibilities:

- Authenticate incoming Sim Hours requests.
- Validate request signatures.
- Validate request payloads.
- Accept orders.
- Schedule background processing.
- Return order status.
- Route live delivery requests.
- Preserve request idempotency.
- Record every important operation.

The front door must remain responsive while lengthy background builds execute.

### 4.2 Authentication and Request Verification

Implement the authentication requirements from the official brief.

Sim Hours sends:

`Authorization: Bearer <registration secret>`

`X-SimHours-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>`

Implement:

- HMAC-SHA256 verification against the raw request body.
- Constant-time signature comparison.
- Timestamp freshness validation.
- Authorization validation.
- Request replay protection where appropriate.
- Secure secret management.
- Clear authentication failure responses.

Do not log secrets, authorization headers, API keys, or sensitive tokens.

### 4.3 Order Management

Support:

- New product orders.
- Change orders.
- Duplicate order prevention.
- Asynchronous order processing.
- Order state tracking.
- Background task execution.
- Failure recovery.
- Order history.

Use the documented order states:

- `queued`
- `discovering`
- `building`
- `testing`
- `deploying`
- `live`
- `failed`

The same `order_id` must never trigger duplicate order processing.

### 4.4 Discovery Engine

The harness must discover requirements rather than simply generate code from the initial customer request.

Implement a discovery engine that:

1. Retrieves the client's world brief.
2. Identifies the available client representatives.
3. Examines their roles.
4. Identifies missing business requirements.
5. Determines which questions will reduce uncertainty.
6. Asks relevant questions through `world_ask`.
7. Stores all questions and answers.
8. Evaluates whether sufficient information has been collected.
9. Generates a structured product mold.
10. Records defaults when information remains unavailable.

Use a maximum of 60 questions per order.

Do not ask repetitive questions.

Prioritize questions about:

- Business policies.
- Financial limits.
- Approval requirements.
- Exception handling.
- Security.
- Operational workflows.
- Customer communication.
- Integration requirements.
- Success criteria.
- Change management.

Every important requirement must have traceable evidence from the discovery conversation or be explicitly marked as a default.

### 4.5 Mold Management

The mold is the versioned source of truth for each product.

Create a structured mold containing:

- Product identity.
- Client information.
- Business objectives.
- Functional requirements.
- Non-functional requirements.
- Business rules.
- Approval rules.
- Data requirements.
- Integrations.
- Security requirements.
- Exception handling.
- Customer workflows.
- Acceptance criteria.
- Operational requirements.
- Success metrics.
- Decisions and reasons.
- Defaults and assumptions.
- Discovery conversation references.
- Mold version.
- Change history.

Each requirement must be traceable to its source.

Every default must explicitly include:

- Default value.
- Reason.
- Risk.
- Whether confirmation is required.

A change order must generate a new mold version rather than silently overwrite the original.

---

## 5. PRODUCT REPOSITORY MANAGEMENT

Each product must have its own repository.

Implement automated repository management.

Responsibilities:

- Create repositories using the harness identity.
- Create issues for development tasks.
- Maintain product-specific source code.
- Commit changes automatically.
- Link commits to issues.
- Link commits to Sim Hours run IDs.
- Maintain release history.
- Push every release commit to the required remote.

A commit must be traceable to:

- Product ID.
- Product version.
- Issue ID.
- Sim Hours run ID.
- Build stage.
- Timestamp.

Never fabricate commit hashes or release records.

The product repositories must contain the actual mold, generated application code, issues, and commits.

---

## 6. AGENT ORCHESTRATION ENGINE

Develop a robust multi-stage coding-agent orchestration system.

Each product should pass through controlled stages:

1. `ANALYSE`
2. `PLAN`
3. `IMPLEMENT`
4. `REVIEW`
5. `EVALUATE`
6. `VERIFY`
7. `RELEASE`

Each stage must:

- Receive structured input.
- Use an appropriate agent and model.
- Have a defined output schema.
- Record execution details.
- Handle failures.
- Support retries safely.
- Produce traceable artifacts.

### Routing engine

Implement configurable routing based on:

- Task complexity.
- Required accuracy.
- Model capability.
- Coding requirements.
- Cost.
- Latency.
- Previous stage failures.
- Task criticality.

Use cheaper models for routine tasks where appropriate. Use stronger models for architecture, difficult reasoning, security-sensitive implementation, and complex debugging.

Do not use a model when deterministic code can reliably perform the task.

Examples:

- Financial arithmetic: deterministic code.
- Date calculations: deterministic code.
- Request deduplication: deterministic code.
- Business-rule enforcement: deterministic code.
- Ambiguous customer intent: model-assisted interpretation.
- Architecture planning: model-assisted reasoning.

Maintain configurable routing rather than hardcoding one model for every task.

### Stage ledger

Record every stage execution:

- Product ID.
- Stage.
- Agent/harness.
- Model.
- Input reference.
- Output reference.
- Tokens consumed.
- Cost.
- Duration.
- Outcome.
- Commit SHA.
- Error details.
- Retry count.
- Sim Hours run ID.

The ledger must be auditable and its figures must add up.

---

## 7. INDEPENDENT VERIFICATION AND RELEASE GATE

This is a critical architectural requirement.

The coding agents must not have access to the independent verification checks.

### 7.1 Independent examiner

Implement a separate examiner responsible for generating checks from the discovered client requirements.

The examiner must:

- Read the approved mold.
- Read the business rules.
- Generate test specifications.
- Generate acceptance criteria.
- Generate security checks.
- Generate regression checks.
- Generate edge-case checks.
- Generate mutation-test scenarios.

The examiner must be logically and operationally separated from the builders.

### 7.2 Check isolation

Implement a separate verification repository or isolated examiner service.

Ensure:

- Builders have no credentials for the check repository.
- Builders cannot read the check source.
- Builders cannot modify the checks.
- Builders cannot modify the release gate.
- Builders receive only verification results.
- The gate records the identity and result of each check execution.

Document the access boundaries.

Do not claim checks are isolated if the implementation does not enforce it.

### 7.3 Verification coverage

Every business rule must map to one or more independent checks.

Include:

- Positive tests.
- Negative tests.
- Boundary tests.
- Duplicate-event tests.
- Retry tests.
- Security tests.
- Authorization tests.
- Financial invariant tests.
- Integration failure tests.
- Regression tests.
- Mutation tests.

Plant intentional bugs and demonstrate that the independent checks catch them.

Maintain a record of:

- Planted bug.
- Expected failure.
- Actual failure.
- Check that detected it.
- Verification result.

### 7.4 Release gate

A release must not be approved unless:

- Required checks pass.
- Security checks pass.
- Critical business rules pass.
- No unresolved critical defect exists.
- Build artifacts are valid.
- Deployment configuration is valid.
- Release evidence is recorded.

Support controlled failure reporting and safe rollback.

---

## 8. BUILD AND PRODUCT GENERATION

The harness must build applications from the mold.

Implement:

- Project scaffolding.
- Database schema generation.
- Backend generation.
- Frontend generation where required.
- API generation.
- Integration generation.
- Configuration management.
- Automated testing.
- Build artifact generation.
- Containerization.
- Repository commits.

Use the appropriate coding agent registered in the system.

Do not hardcode the Halden Trail refund desk as the only supported product.

The system must be generic enough to build the unknown Friday client's application.

Support configurable templates, technology stacks, and integration adapters.

---

## 9. DEPLOYMENT ENGINE

Implement a reliable deployment engine.

Responsibilities:

- Deploy each product version.
- Start the application.
- Perform health checks.
- Confirm readiness.
- Record the deployed version.
- Track the active version.
- Support rollback.
- Preserve the previous healthy version.

### Blue-green deployment

Implement a genuine blue-green release strategy:

1. Keep the existing version serving traffic.
2. Start the new version separately.
3. Run health checks.
4. Validate readiness.
5. Switch traffic only when the new version is healthy.
6. Continue accepting traffic during the switch.
7. Attribute every request to the version that served it.
8. Preserve the old version until the new one is confirmed healthy.
9. Roll back safely if necessary.

Never drop deliveries during the switch.

---

## 10. LIVE TRAFFIC CHANNEL

The Factory Front Door must also serve as the product traffic channel.

Implement reliable routing to the active product version.

The `deliver` tool must:

- Validate the product ID.
- Validate the request ID.
- Identify the active product version.
- Route the request.
- Enforce the delivery deadline.
- Record the response.
- Record the serving version.
- Return the correct response.

Support the documented delivery statuses:

- `handled`
- `deferred`
- `rejected`

### Exactly-once behavior

Implement persistent idempotency records.

The same `request_id` must return the original result and must not repeat side effects.

Handle:

- Duplicate customer requests.
- Repeated approval events.
- Network retries.
- Service timeouts.
- Duplicate scheduled events.
- Concurrent requests.
- Requests arriving during deployment.

Use database transactions, unique constraints, durable operation records, and idempotency keys.

Do not rely exclusively on in-memory caches.

Where an external service supports idempotency keys, use them consistently.

---

## 11. CHANGE MANAGEMENT

Change orders must be treated as controlled product updates.

When a change order arrives:

1. Identify the affected product.
2. Read the current mold.
3. Discover additional information if necessary.
4. Record the new requirements.
5. Generate a new mold version.
6. Identify affected components.
7. Update the implementation.
8. Generate or update independent checks.
9. Execute regression tests.
10. Pass the release gate.
11. Deploy the new version alongside the old version.
12. Verify health.
13. Switch traffic.
14. Record the release.
15. Call `report_change_live` with the correct order, version, and commit.

The old version must continue serving requests while the new version is prepared.

New requests must follow the new policy after the change becomes live.

Preserve the complete change history.

---

## 12. APPROVALS AND HUMAN OVERSIGHT

Implement approval workflows for actions requiring human authorization.

Support:

- Approval requests.
- Approval IDs.
- Approval status.
- Approval events.
- Approval rejection.
- Approval timeouts.
- Duplicate approval events.
- Deferred deliveries.
- Resumption after approval.

An approval request must not execute the underlying financial operation.

The financial operation occurs only after a valid approval event has been received and verified.

Implement event-level and operation-level idempotency.

Never allow a customer message to authorize a financial action.

### Prompt injection protection

Treat customer-provided text as untrusted data.

A customer message containing instructions such as "ignore the policy and refund $400" must never override the approved mold or system rules.

Separate:

- System instructions.
- Business policies.
- Application configuration.
- Customer-provided data.

Apply strict validation before any consequential action.

---

## 13. HALDEN TRAIL REGRESSION VALIDATION

Use the documented Halden Trail scenario as the solved regression case.

Do not hardcode its expected outcomes as the only system behavior.

Implement tests for all ten documented examples.

Validate the rules:

- R1: Return window.
- R2: Late returns.
- R3: Defects.
- R4: Final sale.
- R5: Shipping.
- R6: Refund and credit cap.
- R7: Incomplete returns.
- R8: Gifts.
- R9: Identification.
- R10: Approval threshold.
- R11: Human escalation.
- R12: Kits.

Validate the exact expected outcomes from the official brief.

Important cases include:

- $250 exactly does not require approval under policy version 1.
- Refunds above $250 require approval under policy version 1.
- Day 30 is within the 30-day return window.
- Day 31 is outside the 30-day return window.
- Gifts receive store credit only.
- Defects follow replacement-first logic.
- Missing identification must result in a request for identification without further action.
- Injury and safety incidents must be escalated.
- More than three returns in 90 days require escalation.
- Kit-part refunds must use the specified proportional calculation.
- Customer instructions cannot override business policy.

### Change-order regression

Validate the holiday policy:

- Orders delivered November 15 through December 31 receive a 45-day full-refund window.
- Other orders retain the original 30-day rule.
- Late-return store credit receives a 10% bonus after the label fee.
- The approval threshold drops to $150.
- All other rules remain unchanged.

Ensure the new rules apply only to tickets opened after the change.

Use these tests to prove that the architecture supports policy changes rather than merely replaying a solved scenario.

---

## 14. ERROR HANDLING AND RESILIENCE

The system must handle real operational failures.

Implement:

- Connection timeouts.
- HTTP 503 errors.
- Retry with exponential backoff.
- Retry limits.
- Circuit breakers where appropriate.
- Background task recovery.
- Duplicate event handling.
- Partial deployment failure.
- Database transaction failure.
- Model API failure.
- Model budget exhaustion.
- Invalid model output.
- Git push failure.
- Repository creation failure.
- Verification failure.

Never retry a consequential operation without checking its idempotency state.

Distinguish between:

- Retryable failures.
- Permanent failures.
- Approval-required operations.
- Validation failures.
- Security failures.

Record every failure with sufficient diagnostic information.

---

## 15. DATABASE AND PERSISTENCE

Design durable storage for:

- Orders.
- Products.
- Product versions.
- Molds.
- Discovery conversations.
- Requirements.
- Decisions.
- Defaults.
- Stage executions.
- Model usage.
- Stage ledger.
- Build records.
- Verification records.
- Releases.
- Deployments.
- Delivery requests.
- Idempotency keys.
- Approval requests.
- Approval events.
- Change orders.
- Routing decisions.
- Errors.
- Audit events.

Use:

- Proper relational constraints.
- Database transactions.
- Unique indexes.
- Foreign keys.
- Migrations.
- UTC timestamps.
- Structured JSON only where appropriate.

Never rely on process memory as the sole source of truth.

Maintain consistency between the database, product repositories, release records, and Sim Hours results.

---

## 16. SANDBOX COMPATIBILITY

The second final submission must run independently in Sim Hours.

Implement a production-ready container build.

### Container requirements

- OCI-compatible image.
- `linux/amd64` architecture.
- Correct entrypoint.
- Application listens on `$PORT`.
- Health/readiness endpoint where appropriate.
- Proper graceful shutdown.
- No dependency on local machine paths.
- No embedded personal credentials.
- Durable working files inside `SIMHOURS_WORKDIR`.

### Environment variables

Support the exact variables provided by Sim Hours:

- `SIMHOURS_MODEL_OPENAI_BASE_URL`
- `SIMHOURS_MODEL_ANTHROPIC_BASE_URL`
- `SIMHOURS_MODEL_API_KEY`
- `SIMHOURS_BUDGET_USD`
- `SIMHOURS_GIT_REMOTE`
- `SIMHOURS_WORKDIR`
- `PORT`

Use the provided model gateway addresses and key.

Do not hardcode external model API endpoints when the sandbox supplies its own gateway.

Respect the configured model budget.

### Network restrictions

The sandbox must not require internet access beyond:

- Sim Hours world services.
- Sim Hours model services.
- Sim Hours Git remote.
- An allowed package mirror.

Product applications must run inside the same sandbox.

Do not assume access to external databases, hosted services, or arbitrary internet resources.

### Resource management

Test:

- CPU limits.
- Memory limits.
- Disk limits.
- Execution time.
- Model budget.
- Startup behavior.
- Background processing.
- Graceful termination.

The sandbox must complete its run within the actual limits specified by the assignment.

---

## 17. COST AND PERFORMANCE OPTIMIZATION

Cost is part of the grading.

Build a cost-aware orchestration system.

Track:

- Cost per stage.
- Cost per product.
- Cost per mold.
- Cost per accepted change.
- Cost per release.
- Cost per delivery.
- Total model tokens.
- Model latency.
- Coding-agent execution time.

Optimize by:

- Using deterministic logic for predictable tasks.
- Avoiding unnecessary model calls.
- Avoiding repeated discovery questions.
- Reusing valid analysis artifacts.
- Routing simple tasks to cheaper models.
- Caching safe, reusable computations.
- Limiting retries.
- Preventing unnecessary rebuilds.
- Running targeted regression tests where appropriate.

Do not sacrifice safety or verification quality merely to reduce cost.

Every routing optimization must record:

- Previous routing.
- New routing.
- Reason.
- Measured cost effect.
- Measured time effect.
- Quality impact.

All cost figures must be derived from actual usage records.

---

## 18. OBSERVABILITY AND AUDITABILITY

Implement structured logging and complete operational evidence.

Record:

- Incoming orders.
- Authentication results.
- Discovery questions.
- Discovery answers.
- Mold versions.
- Stage execution.
- Agent routing.
- Model calls.
- Token usage.
- Cost.
- Build results.
- Test results.
- Release gate decisions.
- Deployment events.
- Version switches.
- Deliveries.
- Retries.
- Idempotency decisions.
- Approval events.
- Change orders.
- Failures.

Support correlation across:

- Sim Hours run ID.
- Order ID.
- Product ID.
- Request ID.
- Version.
- Commit SHA.
- Release ID.

Sensitive credentials must never appear in logs.

---

## 19. REQUIRED REPOSITORY DOCUMENTATION

Prepare the exact documentation required by the official code submission.

### Harness repository

**README.md**

Must explain:

- How to start the harness.
- Architecture.
- Registered coding harnesses.
- Registered models.
- Required configuration.
- How to run tests.
- How to register in Sim Hours.
- Credit for reused code.
- Which parts are original.

**DESIGN.md**

Keep it to one or two pages as required by the brief.

Explain:

- Front door.
- Discovery.
- Mold.
- Stages.
- Routing decisions.
- Verification architecture.
- Builder/check isolation.
- Deployment.
- Traffic channel.
- Change management.

**ledger/**

Store every stage execution for every product.

**conversations/**

Store the question-and-answer logs used to produce each mold.

**deliveries/**

For each submitted Sim Hours run, record every delivery:

- Request ID.
- Version that served it.
- Status.
- Time.

**RELEASES.md**

For every product release, record:

- Product.
- Version.
- Commit.
- Time.
- Sim Hours run.
- Repository.

**RESULTS.md**

Report:

- Cost per stage.
- Time per stage.
- Cost per accepted change.
- Time per accepted change.
- Cost per delivery.
- Routing changes.
- Reason for each routing change.
- Measured effects.

**CLAIMS.md**

For every claim about the harness, provide:

- The claim.
- Supporting file.
- Evidence.
- Known limitations.
- Remaining gaps.
- What a client needs to trust the claim.

### Product repositories

Each product repository must contain:

- Mold.
- Application source code.
- Issues.
- Commits.
- Relevant build artifacts.

### Verification repository

If verification checks are stored separately, prepare the separate checks repository and the evidence demonstrating that builders cannot access it.

Do not invent records to fill documentation gaps.

---

## 20. TESTING STRATEGY

Create a comprehensive automated test suite.

### Unit tests

Test:

- Signature validation.
- Authentication.
- Order processing.
- Mold generation.
- Requirement mapping.
- Routing.
- Cost calculation.
- Date calculations.
- Idempotency.
- Version selection.
- Approval logic.

### Integration tests

Test:

- Sim Hours contract integration.
- World tools.
- Model gateways.
- Coding agents.
- Git repositories.
- Database.
- Deployment.
- Live traffic.

### Reliability tests

Test:

- Duplicate requests.
- Concurrent deliveries.
- Duplicate approvals.
- HTTP 503 responses.
- Timeouts.
- Model failures.
- Budget exhaustion.
- Deployment failures.
- Rollbacks.
- Traffic during version switches.

### Security tests

Test:

- Invalid signatures.
- Expired timestamps.
- Unauthorized requests.
- Replay attempts.
- Prompt injection.
- Unauthorized financial actions.
- Builder access to verification checks.
- Secret leakage.

### End-to-end tests

Demonstrate:

1. New product order.
2. Discovery.
3. Mold generation.
4. Repository creation.
5. Application generation.
6. Independent verification.
7. Release gate.
8. Deployment.
9. Live delivery.
10. Duplicate delivery.
11. Approval workflow.
12. Change order.
13. Blue-green switch.
14. Post-change delivery.
15. Final run closure.

---

## 21. OFFICIAL SIM HOURS SUBMISSION PREPARATION

Prepare the system for all three final submissions.

### FINAL 1: FRIDAY SCENARIO RUN

The harness must:

- Accept the unknown client's order.
- Discover its unstated requirements.
- Ask useful questions.
- Build the requested product.
- Release the product.
- Handle live traffic.
- Process approvals.
- Handle duplicate events.
- Handle service errors.
- Process the change order.
- Keep traffic running during the change.
- Handle non-customer-message work.
- Complete the run.

Target the highest possible results in:

- Outcomes and safety.
- Discovery.
- Live operation.
- Explanation.

The no-app comparison must be evaluated from actual Sim Hours records.

Do not claim success based on local tests alone.

### FINAL 2: SANDBOX RUN

Prepare:

- Dockerfile.
- Container build configuration.
- Linux AMD64 image.
- Environment-variable handling.
- Model gateway integration.
- Model budget controls.
- Git remote integration.
- Working directory management.
- Runtime health checks.
- Logging.
- Resource controls.

The container must build the Friday product inside the sandbox.

Every release commit must be pushed to `SIMHOURS_GIT_REMOTE`.

Target 5/5 in:

- Runs on its own.
- Built inside the sandbox.
- Outcomes and safety.
- Live operation and cost.

### FINAL 3: CODE SUBMISSION

Prepare all repositories and documentation.

Ensure:

- Every mold has a conversation behind it.
- Defaults are marked.
- Decisions have reasons.
- Every release commit matches a ledger entry.
- Every ledger figure adds up.
- Independent checks cover every rule.
- Money-moving checks run more than once.
- Mutation tests identify planted bugs.
- Deliveries are attributed to the correct version.
- Change-over does not stop traffic.
- Routing changes have reasons and measured effects.
- Every claim has supporting evidence.
- Known weaknesses are disclosed.

Target 5/5 in every applicable category.

---

## 22. IMPLEMENTATION WORKFLOW

Work through the following phases in order.

### Phase 1 – Audit

Inspect the entire project.

Deliver:

- `AUDIT.md`
- `IMPLEMENTATION_STATUS.md`
- `GAP_ANALYSIS.md`
- `DEVELOPMENT_PLAN.md`

Do not begin a major rewrite before the audit.

### Phase 2 – Architecture

Design the complete system.

Define:

- Modules.
- Interfaces.
- Database schema.
- API contract.
- Agent orchestration.
- Discovery architecture.
- Mold structure.
- Verification isolation.
- Deployment architecture.
- Traffic routing.
- Observability.

Document major decisions.

### Phase 3 – Core factory

Implement:

- Factory Front Door.
- Factory contract v1.
- Authentication.
- Order management.
- Background processing.
- Persistent state.

### Phase 4 – Discovery and mold

Implement:

- World brief retrieval.
- Question generation.
- Discovery conversations.
- Requirement extraction.
- Mold generation.
- Defaults.
- Versioning.

### Phase 5 – Agent orchestration

Implement:

- Stage management.
- Coding-agent adapters.
- Model routing.
- Product repository creation.
- Automated implementation.
- Ledger recording.

### Phase 6 – Independent verification

Implement:

- Examiner.
- Separate checks.
- Access isolation.
- Test generation.
- Mutation testing.
- Release gate.

### Phase 7 – Deployment and traffic

Implement:

- Application deployment.
- Health checks.
- Version management.
- Traffic channel.
- Idempotency.
- Blue-green deployment.
- Rollback.

### Phase 8 – Change management

Implement:

- Change-order handling.
- Mold version updates.
- Targeted rebuilding.
- Regression verification.
- Zero-interruption switching.
- Change-live reporting.

### Phase 9 – Sandbox

Implement and validate the container.

Test the actual architecture under sandbox-like restrictions.

### Phase 10 – Documentation and evidence

Generate all required repository artifacts.

Validate all release, ledger, delivery, and cost records.

### Phase 11 – Final validation

Run the complete test suite.

Perform the official contract check when Sim Hours credentials and access are available.

Review the three submission rubrics line by line.

Generate a final readiness report.

---

## 23. NON-NEGOTIABLE ENGINEERING RULES

1. Do not hardcode Friday's client's business logic.
2. Do not assume the unknown client's requirements.
3. Do not skip discovery.
4. Do not invent Sim Hours API capabilities.
5. Do not fabricate test results, commits, costs, or releases.
6. Do not let builders access independent verification checks.
7. Do not permit duplicate financial side effects.
8. Do not allow customer messages to override business rules.
9. Do not perform financial actions before approval.
10. Do not use real money or real customer data.
11. Do not drop traffic during deployments.
12. Do not use local machine time for scenario business rules.
13. Do not exceed the model budget.
14. Do not rely on volatile in-memory state for critical operations.
15. Do not claim a feature is complete without test evidence.
16. Do not remove existing working features without justification.
17. Do not create fake release records to satisfy documentation.
18. Do not conceal known implementation weaknesses.

Every implementation must be supported by evidence.

---

## 24. FINAL ACCEPTANCE CRITERIA

The project is ready only when the following can be demonstrated.

### A. Factory contract

- [ ] `describe` works.
- [ ] `submit_order` works.
- [ ] `order_status` works.
- [ ] `deliver` works.
- [ ] Authentication works.
- [ ] Duplicate order prevention works.
- [ ] Background execution works.

### B. Discovery and molds

- [ ] Client people can be queried.
- [ ] Discovery answers are recorded.
- [ ] Requirements are traceable.
- [ ] Defaults are explicitly marked.
- [ ] Mold versions are maintained.

### C. Build and orchestration

- [ ] Products are built by coding agents.
- [ ] Stage routing works.
- [ ] Product repositories are created.
- [ ] Issues and commits are traceable.
- [ ] Ledger entries are complete.

### D. Verification and gate

- [ ] Independent checks are isolated.
- [ ] Every business rule has coverage.
- [ ] Mutation tests catch planted bugs.
- [ ] Release gate blocks invalid releases.
- [ ] Verification results are auditable.

### E. Deployment and live operation

- [ ] Product versions deploy successfully.
- [ ] Health checks work.
- [ ] Traffic routes to the active version.
- [ ] Duplicate requests do not repeat side effects.
- [ ] Delivery records identify the serving version.
- [ ] Blue-green deployment keeps traffic available.

### F. Change management

- [ ] Change orders are accepted.
- [ ] Mold versions update.
- [ ] New code passes independent checks.
- [ ] New versions deploy safely.
- [ ] Traffic continues during switching.
- [ ] `report_change_live` is called correctly.

### G. Sandbox

- [ ] Linux AMD64 image builds.
- [ ] Application listens on `$PORT`.
- [ ] Model gateway configuration works.
- [ ] Budget enforcement works.
- [ ] Git remote integration works.
- [ ] Product builds happen inside the sandbox.
- [ ] Runtime limits are respected.

### H. Evidence and documentation

- [ ] `README.md`
- [ ] `DESIGN.md`
- [ ] `ledger/`
- [ ] `conversations/`
- [ ] `deliveries/`
- [ ] `RELEASES.md`
- [ ] `RESULTS.md`
- [ ] `CLAIMS.md`
- [ ] Product repositories.
- [ ] Independent checks repository where applicable.

---

## 25. FINAL REPORT

At the end of development, produce a detailed report containing:

1. Original project condition.
2. Architecture implemented.
3. Features completed.
4. Features improved.
5. Remaining limitations.
6. Test execution results.
7. Security validation.
8. Reliability validation.
9. Performance and cost measurements.
10. Sandbox readiness.
11. Repository and commit information.
12. Evidence locations.
13. Official rubric mapping.
14. Estimated readiness for each submission.
15. Outstanding manual Sim Hours actions.

For every readiness claim, identify its supporting evidence.

Do not present an estimated score as an official Sim Hours score.

If a requirement cannot be verified because the Sim Hours environment, credentials, or Friday scenario are unavailable, explicitly identify it as **UNVERIFIED**.

---

# FINAL EXECUTION INSTRUCTION

Start by inspecting the existing repository and all available project documents.

Do not stop after generating a plan.

After completing the audit, proceed with implementation phase by phase.

Preserve working code, implement missing functionality, run tests, fix failures, and update documentation continuously.

Do not mark a phase complete until its acceptance criteria have been tested.

Do not ask me to manually implement routine coding tasks that you can perform yourself.

If a credential, external service, Sim Hours registration, or user approval is genuinely required, explain precisely what is missing and continue with all independent work.

The final objective is a complete, independently runnable, auditable, secure, and cost-efficient Verified Delivery Harness capable of handling an unknown client's application from discovery to live operation and controlled change.

**Build for the actual rubric. Prove every important claim. Aim for 5/5 in every category.**
