"""Builds simhours/package/world.yaml (world.v3, software domain, builtin kinds only). Run: PYTHONPATH=<pyyaml> python simhours/package/build_world.py
STATUS: local authoring helper; the world is NOT admitted until Sim Hours checks it."""
import sys, yaml
from pathlib import Path

DOMAIN = {"id": "software", "version": "1.2.0", "hash": "sha256:246520f664faaf9df0463c8f28451aed8ef621440ec10497fe865cee4ba52a39"}
IN, OUT = {"id": "in", "direction": "in"}, {"id": "out", "direction": "out"}
C, X = [], []


def comp(i, title, kind, col, row, team, label, stat, config, ports=(IN, OUT), **p):
    C.append({"id": i, "title": title, "fidelity": "simulated", "use": {"type": "builtin", "ref": f"builtin/{kind}@1"},
              "props": {"team": team, "label": label, "stat": stat, "config": [[a, b] for a, b in config], **p, "ports": list(ports)},
              "layout": {"col": col, "row": row}})


def link(i, a, b, kind, proto):
    X.append({"id": i, "from": {"component": a, "port": "out"}, "to": {"component": b, "port": "in"}, "kind": kind, "protocol": proto})


# --- market edge
comp("mail-gateway", "Mail gateway (sandbox)", "external_api", 0, 2, "integrations", "EXTERNAL API · MAIL SANDBOX", "99.9% delivered",
     [("Mode", "sandbox: nothing leaves"), ("Lookup", "by idempotency key")], inbound={"to": "inbound-events", "reply_bp": 1500, "reply_lag_min": 20, "bounce_bp": 200})
comp("inbound-events", "inbound_events", "queue", 1, 2, "operator", "QUEUE", "pending 1", [("Holds", "customer replies and bounces")], rate_per_min=0, first_id=910000, max_attempts=3, retry_after_min=1, backoff="linear")
comp("inbound-worker", "inbound-worker", "worker", 2, 2, "operator", "WORKER", "1 replica", [("Drains", "inbound_events"), ("Records", "reply, opt-out and bounce state")],
     source="inbound-events", rules=[{"on": "reply", "enqueue": {"store": "agent-tasks", "ratio_bp": 10000, "attrs": {"task": "reply", "source": "automated"}}}], batch_per_min=60)
# --- work queue and agents
comp("agent-tasks", "agent_tasks", "queue", 3, 2, "operator", "QUEUE · TASKS", "pending 3", [("Holds", "tasks for the six agents"), ("Lease", "30 min, 3 retries")],
     producers=[{"id": "reply-tasks", "per_min": 1, "attrs": {"task": "reply", "source": "automated"}}, {"id": "outreach-tasks", "per_min": 1, "attrs": {"task": "intro", "source": "automated"}}],
     first_id=920000, max_attempts=3, retry_after_min=1, backoff="linear")
comp("conversation-agent", "conversation-agent", "worker", 4, 1, "operator", "WORKER · AGENT", "1 replica", [("Role", "answers customer replies"), ("Tools", "quote_price, send_message, draft_message")],
     source="agent-tasks", target="send-outbox", accepts={"task": ["reply"]}, batch_per_min=30)
comp("outreach-agent", "outreach-agent", "worker", 4, 3, "operator", "WORKER · AGENT", "1 replica", [("Role", "first messages and follow-ups"), ("Templates", "intro, follow-up")],
     source="agent-tasks", target="send-outbox", accepts={"task": ["intro", "followup"]}, batch_per_min=30)
comp("scheduler", "scheduler", "worker", 3, 4, "operator", "WORKER · CRON", "heartbeat 15 min", [("Heartbeat", "every 15 min"), ("Emits", "follow-up and outreach events")],
     jobs=[{"id": "followups", "every_min": 15, "do": "enqueue", "store": "agent-tasks", "count": 1, "attrs": {"task": "followup", "source": "automated"}}])
comp("send-outbox", "send_outbox", "outbox", 5, 2, "operator", "OUTBOX TABLE", "pending 4", [("Table", "send_outbox (operator-db)"), ("Dead after", "3 attempts")],
     first_id=930000, max_attempts=3, retry_after_min=1, backoff="linear", leads=40)
comp("policy-gate", "policy gate / kill switch", "gate", 6, 1, "operator", "GATE", "open", [("Holds when engaged", "all automated sends"), ("Flipped by", "owner console")],
     target="sender", holds={"source": ["automated"]}, engaged=0)
comp("sender", "sender", "worker", 6, 2, "operator", "WORKER · SEND", "1 replica", [("Drains", "send_outbox"), ("Skips", "replied and opted-out leads")],
     source="send-outbox", target="mail-gateway", lead_state=["replied", "opted_out"], batch_per_min=40)
# --- context
comp("model-provider", "model provider", "external_api", 4, 0, "integrations", "EXTERNAL API · LLM", "p95 2.1 s", [("Models", "scripted + live adapter"), ("Budget", "$1/run, $5/day")], key_version=1)
comp("product-feed", "product registry feed", "external_api", 1, 4, "owner", "EXTERNAL API · REGISTRY", "approved prices", [("Holds", "approved prices and evidence-linked claims"), ("Source of truth", "product registry")], key_version=1)
comp("context-refresher", "context refresher", "worker", 2, 4, "operator", "WORKER · CONTEXT", "refresh 30 min", [("Builds", "agent context bundles"), ("Reads", "product registry feed")],
     jobs=[{"id": "refresh-registry", "every_min": 30, "do": "refresh", "provider": "product-feed"}])
# --- pilot hand-off
comp("pilot-tasks", "pilot_tasks", "queue", 3, 5, "operator", "QUEUE · PILOTS", "pending 0", [("Holds", "approved pilot orders")], first_id=940000, max_attempts=3, retry_after_min=2, backoff="linear")
comp("pilot-agent", "pilot-agent", "worker", 4, 5, "operator", "WORKER · AGENT", "1 replica", [("Role", "submit and track pilot orders"), ("Key", "one order id and one run id per pilot")],
     source="pilot-tasks", target="factory-front-door", batch_per_min=10)
comp("factory-front-door", "Factory Contract v1 front door", "external_api", 5, 5, "harness", "EXTERNAL API · WEEK 2 HARNESS", "orders ok", [("Tools", "submit_order, order_status"), ("Signing", "Standard Webhooks")], key_version=1)
# --- owner, observability, infra
comp("owner-approvals", "owner approvals chat", "chat", 7, 1, "owner", "CHAT", "2 waiting", [("Holds", "approval requests and decisions")],
     threads=[{"id": "t-approvals", "title": "Approvals", "messages": [{"at_min": 0, "sender": "operator", "text": "Approval waiting: reply with a price claim the registry does not back."}]}])
comp("audit-log", "audit log", "audit_log", 7, 2, "operator", "AUDIT LOG", "append only", [("Records", "kill switch, approvals, policy changes")], staff=["owner", "operator"])
comp("outbound-stats", "outbound stats", "stats_board", 7, 3, "operator", "STATS BOARD", "sent today 12", [("Counts", "sends, replies, bounces"), ("Window", "24 h")], sources=["send-outbox", "mail-gateway"], window_hours=24)
comp("operator-db", "operator-db", "postgres", 6, 4, "operator", "POSTGRES", "38 connections", [("Engine", "PostgreSQL (SQLite in tests)"), ("Tables", "op_memory, op_operations, op_reply_claims, op_tasks, op_approvals")], ports=(IN,))
comp("owner-console", "owner console", "ui_app", 8, 1, "owner", "UI APP", "5 calls goal / 28 days", [("Shows", "approvals, risks, reports"), ("Controls", "kill switch")], ports=(OUT,))
comp("runbooks", "owner rules and runbooks", "knowledge_base", 8, 3, "owner", "KNOWLEDGE BASE", "15 rules", [("Holds", "RULES.md OR-01..OR-15, restart runbook")], ports=(IN,),
     docs=[{"id": "kb-rules", "title": "Owner rules", "kind": "policy", "owner": "owner", "updated": "2026-12-01", "status": "current", "keywords": ["rules", "approval", "opt-out"], "lines": ["Never contact an opted-out prospect.", "Quote only registry prices."]}])

# --- connectors
for a, b, k, p in [("mail-gateway", "inbound-events", "stream", "webhook"), ("inbound-events", "inbound-worker", "stream", "sqs"), ("inbound-worker", "agent-tasks", "stream", "sqs"),
                   ("agent-tasks", "conversation-agent", "stream", "sqs"), ("agent-tasks", "outreach-agent", "stream", "sqs"), ("scheduler", "agent-tasks", "stream", "sqs"),
                   ("conversation-agent", "send-outbox", "stream", "sql"), ("outreach-agent", "send-outbox", "stream", "sql"), ("send-outbox", "sender", "stream", "sql"),
                   ("policy-gate", "sender", "query", "rest"), ("sender", "mail-gateway", "stream", "smtp"), ("conversation-agent", "model-provider", "query", "rest"),
                   ("outreach-agent", "model-provider", "query", "rest"), ("product-feed", "context-refresher", "query", "rest"), ("context-refresher", "conversation-agent", "query", "rest"),
                   ("pilot-tasks", "pilot-agent", "stream", "sqs"), ("pilot-agent", "factory-front-door", "query", "mcp"), ("owner-console", "policy-gate", "query", "rest"),
                   ("owner-console", "owner-approvals", "query", "rest"), ("conversation-agent", "owner-approvals", "query", "rest"), ("sender", "audit-log", "stream", "sql"),
                   ("send-outbox", "outbound-stats", "query", "sql"), ("send-outbox", "operator-db", "query", "sql"), ("runbooks", "owner-console", "query", "rest")]:
    link(f"{a}-to-{b}", a, b, k, p)

# only the first runbooks/owner-console link direction needs an out port on runbooks; give it one
for c in C:
    if c["id"] == "runbooks":
        c["props"]["ports"] = [IN, OUT]
    if c["id"] == "owner-console":
        c["props"]["ports"] = [IN, OUT]
    if c["id"] == "operator-db":
        c["props"]["ports"] = [IN, OUT]

world = {"schema": "world.v3", "id": "software/operator-agent-system", "version": "1.0.0", "title": "Operator agent system", "domain": DOMAIN,
         "components": C, "connectors": X, "context": {}, "people": [],
         "description": "A small business whose sales are run by a lead agent and specialist agents under an owner's rules. Customer replies reach a mail gateway sandbox and an inbound worker; "
                        "tasks go to a conversation agent and an outreach agent, which write drafts to a send outbox; a policy gate and a sender release them to the mail gateway. "
                        "A context refresher pulls the product registry's approved prices, a pilot agent places pilot orders through the Week 2 harness's Factory Contract v1 front door, "
                        "and the owner approves and stops work from a console. Everything here is simulated.\n",
         "summary": None, "codebase": None, "assets": []}

CARDS = {
 "mail-gateway": ("The simulated mail service. Sends stay in the sandbox; replies and bounces come back as events.", "integrations"),
 "inbound-events": ("Holds customer replies and bounces until the inbound worker records them.", "operator"),
 "inbound-worker": ("Records each reply, opt-out and bounce against the lead, then queues a reply task.", "operator"),
 "agent-tasks": ("The work queue the lead agent fills; each specialist takes the task types it accepts.", "operator"),
 "conversation-agent": ("Answers customer replies from the product registry's prices and claims and drafts the reply.", "operator"),
 "outreach-agent": ("Writes first messages and follow-ups from approved templates.", "operator"),
 "scheduler": ("Heartbeat: wakes every 15 minutes and queues follow-up work that is due.", "operator"),
 "send-outbox": ("Drafted messages wait here until the sender releases them.", "operator"),
 "policy-gate": ("The owner's kill switch. When engaged it holds automated sends; nothing changes until the owner resumes.", "owner"),
 "sender": ("Sends each drafted message to the mail gateway, skipping leads who replied or opted out.", "operator"),
 "model-provider": ("The language model the agents call. Spend is capped per run and per day.", "operator"),
 "product-feed": ("The product registry's approved prices and evidence-linked claims: the only source of a quotable price.", "owner"),
 "context-refresher": ("Refreshes the product facts every agent reads, on a schedule.", "operator"),
 "pilot-tasks": ("Holds approved pilot orders waiting to be submitted to the delivery harness.", "operator"),
 "pilot-agent": ("Submits each approved pilot order once and tracks its status.", "operator"),
 "factory-front-door": ("The Week 2 delivery harness front door (Factory Contract v1): submit_order and order_status.", "harness"),
 "owner-approvals": ("Where approval requests and the owner's decisions are posted.", "owner"),
 "audit-log": ("Append-only record of kill switch changes, approvals and policy changes.", "operator"),
 "outbound-stats": ("Counts sends, replies and bounces for the owner's report.", "operator"),
 "operator-db": ("Durable state: memory, operation ledger, reply claims, tasks, approvals.", "operator"),
 "owner-console": ("What the owner sees: approvals, risks and reports, and the kill switch.", "owner"),
 "runbooks": ("The owner's written rules and the restart runbook.", "owner"),
}
for c in C:
    pu, ow = CARDS[c["id"]]
    c["props"]["card"] = {"purpose": pu, "owner": ow}

import json
world = json.loads(json.dumps(world))
Path(__file__).with_name("world.yaml").write_text(yaml.safe_dump(world, sort_keys=False, width=140, allow_unicode=True), encoding="utf-8")
print("components", len(C), "connectors", len(X))
