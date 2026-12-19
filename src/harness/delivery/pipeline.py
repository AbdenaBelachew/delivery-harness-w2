"""Build pipeline: discovery -> mold -> ANALYSE, PLAN, IMPLEMENT, REVIEW, EVALUATE, VERIFY (independent), RELEASE -> live.
Model stages go through Router + Agent; EVALUATE/VERIFY/RELEASE are deterministic. Every stage writes a stage_ledger row.
Retries are bounded; each order is claimed atomically so it is never processed twice. All wiring is injectable."""
import inspect
import json
import logging
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from harness.delivery.agents import NON_RETRYABLE, Agent, BadOutput, redact
from harness.delivery.sandbox import IsolationUnavailable, Limits, has_tests, run_bounded, run_product_tests, scrubbed_env
from harness.delivery.contract import PRODUCT_CONTRACT
from harness.delivery.world_mcp import HELPER as WORLD_MCP_HELPER
from harness.core.db import Db, utcnow
from harness.delivery.discovery import discover
from harness.verification.examiner import Examiner, release_gate, sanitize
from harness.delivery.mold import Mold
from harness.core.registry import Registry
from harness.delivery.repo import ProductRepo, RepoError
from harness.delivery.routing import Router
from harness.world.client import background_world_allowed, https_url, release_urls

logger = logging.getLogger("harness.pipeline")


def contract_version(v: str) -> str:
    """Internal 'v3' -> contract release string '3.0.0'."""
    return f"{v.lstrip('v')}.0.0" if v.lstrip('v').isdigit() else v


class BudgetExceeded(Exception):
    pass


@dataclass
class Pipeline:
    db: Db
    workdir: str
    world: object
    agent: Agent
    examiner: Examiner
    registry: Registry
    deployer: object | None = None            # deployer(product_id, version, repo_path) -> (handler, health)
    router: Router = field(default_factory=Router)
    models: dict = field(default_factory=lambda: {"strong": "strong-model", "cheap": "cheap-model"})  # labels -> real model ids (config)
    git_remote: str = ""
    budget_usd: float = 0.0                    # <= 0: no limit configured
    max_attempts: int = 3
    max_stage_retries: int = 2
    test_command: tuple[str, ...] = (sys.executable, "-m", "pytest", "-q")
    test_timeout: float = 120.0
    sleep: object = time.sleep
    world_factory: object = None               # payload -> World (per-order world credentials from submit_order)
    public_url: str = ""                       # externally reachable base URL of the front door (for release webhook_url)
    agent_for: object = None                   # payload -> Agent: per-order model gateway (falls back to self.agent when None)
    _pend: dict = field(default_factory=dict)  # per (order, stage) agent result awaiting its ledger row
    examiner_for: object = None                # (payload, agent) -> Examiner bound to this order's gateway
    _examiners: dict = field(default_factory=dict)
    _agents: dict = field(default_factory=dict)      # order_id -> Agent (an order's gateway never serves another order)
    _reserved: dict = field(default_factory=dict)    # budget key -> cost reserved for in-flight model calls
    _blk: object = field(default_factory=threading.Lock)

    # ---------- helpers ----------
    def _set_state(self, order_id, state):
        with self.db.lock:
            self.db.conn.execute("UPDATE orders SET state=?, updated_at=? WHERE order_id=?", (state, utcnow(), order_id))

    def _audit(self, kind, ref, detail):
        with self.db.lock:
            self.db.conn.execute("INSERT INTO audit_events (kind,ref,detail,created_at) VALUES (?,?,?,?)", (kind, ref, str(detail)[:1000], utcnow()))

    def spent(self, order_id=None, run_id=None) -> float:
        """Spend of ONE run (by Sim Hours run id, else by order); no arguments = whole ledger (reporting only, never a budget check)."""
        with self.db.lock:
            if run_id:
                q, a = "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger WHERE simhours_run_id=?", (run_id,)
            elif order_id:
                q, a = "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger WHERE order_id=?", (order_id,)
            else:
                q, a = "SELECT COALESCE(SUM(cost_usd),0) FROM stage_ledger", ()
            return self.db.conn.execute(q, a).fetchone()[0]

    def remote_for(self, product_id: str) -> str:
        """One remote cannot hold several unrelated product histories on `main`; a `{product_id}` placeholder in the configured remote
        gives each product its own repository. Without the placeholder the remote is used as given (single-product setups)."""
        return self.git_remote.replace("{product_id}", product_id) if self.git_remote else ""

    def _key(self, order_id, run_id): return run_id or order_id

    def _agent(self, order_id) -> Agent:
        return self._agents.get(order_id) or self.agent

    def _reserve(self, order_id, run_id, stage, model, payload) -> tuple[float, int | None]:
        """Atomically check run spend + in-flight reservations against the budget, then reserve this call's worst-case cost.

        When the full max_tokens reservation does not fit, shrink the completion length so the reserved
        worst case still fits. The call is refused only when even the minimum completion cannot fit.
        """
        if self.budget_usd <= 0:
            return 0.0, None
        agent = self._agent(order_id)
        estimate = getattr(agent, "estimate", None)
        if not estimate:
            return 0.0, None
        with self._blk:
            k = self._key(order_id, run_id)
            remaining = self.budget_usd - self.spent(order_id, run_id) - self._reserved.get(k, 0.0)
            full = float(estimate(stage, model, payload))
            max_tokens = None
            est = full
            if full > remaining:
                afford = getattr(agent, "affordable_max_tokens", None)
                max_tokens = afford(model, payload, remaining) if afford else None
                if not max_tokens:
                    self._log_reservation("rejected", order_id, stage, model, payload, agent, full, remaining, None)
                    raise BudgetExceeded(f"budget {self.budget_usd} exhausted before {stage}: reservation {full:.4f} exceeds remaining {remaining:.4f}")
                est = float(estimate(stage, model, payload, max_tokens))
                if est > remaining:
                    self._log_reservation("rejected", order_id, stage, model, payload, agent, est, remaining, max_tokens)
                    raise BudgetExceeded(f"budget {self.budget_usd} exhausted before {stage}: reservation {est:.4f} exceeds remaining {remaining:.4f}")
            self._reserved[k] = self._reserved.get(k, 0.0) + est
            self._log_reservation("accepted", order_id, stage, model, payload, agent, est, remaining, max_tokens)
        return est, max_tokens

    def _log_reservation(self, decision, order_id, stage, model, payload, agent, reservation, remaining, max_tokens):
        parts = getattr(agent, "reservation_parts", None)
        detail = parts(model, payload, max_tokens) if parts else {}
        logger.info(
            "model_reservation %s order_id=%s stage=%s model=%s input_cost=%.6f output_reservation=%.6f remaining=%.6f max_tokens=%s basis=%s reservation=%.6f",
            decision, order_id, stage, model, float(detail.get("input_cost") or 0.0), float(detail.get("output_reservation") or reservation),
            remaining, detail.get("max_tokens") if detail else max_tokens, detail.get("basis") or "unknown", reservation)

    def _call_agent(self, order_id, stage, model, payload, max_tokens):
        agent = self._agent(order_id)
        params = inspect.signature(agent.run).parameters
        if max_tokens is not None and ("max_tokens" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())):
            return agent.run(stage, model, payload, max_tokens=max_tokens)
        return agent.run(stage, model, payload)

    def _release(self, order_id, run_id, est):
        if est:
            with self._blk:
                k = self._key(order_id, run_id)
                self._reserved[k] = max(0.0, self._reserved.get(k, 0.0) - est)

    def _ledger(self, order_id, product_id, stage, run_id, *, agent, model="", label="", tin=0, tout=0, cost=0.0, dur=0, outcome, sha=None,
                retry=0, error=None, inref=None, outref=None, cost_basis="recorded"):
        with self.db.lock:
            self.db.conn.execute(
                "INSERT INTO stage_ledger (product_id,stage,agent,model,tokens_in,tokens_out,cost_usd,duration_ms,outcome,commit_sha,retry_count,"
                "simhours_run_id,created_at,input_ref,output_ref,error,order_id,model_label) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (product_id, stage, agent, model, tin, tout, cost, dur, outcome, sha, retry, run_id, utcnow(), inref, outref, error, order_id, label))
        Path(self.workdir, "ledger").mkdir(parents=True, exist_ok=True)
        with open(Path(self.workdir, "ledger", f"{product_id}.jsonl"), "a") as f:
            f.write(json.dumps({"stage": stage, "agent": agent, "model": model, "tokens_in": tin, "tokens_out": tout, "cost_usd": cost,
                                "cost_basis": cost_basis, "duration_ms": dur, "outcome": outcome, "commit_sha": sha, "retry": retry,
                                "run_id": run_id, "order_id": order_id, "error": error}) + "\n")

    def _model_stage(self, order_id, product_id, stage, run_id, payload, criticality="low"):
        """Route, budget-check, call the agent with bounded retries on bad output / transient errors, ledger every attempt."""
        last = None
        for retry in range(self.max_stage_retries + 1):
            label = self.router.route("code", stage, criticality, retry)
            model = self.models.get(label, label)
            est, max_tokens = self._reserve(order_id, run_id, stage, model, payload)
            t0 = time.monotonic()
            try:
                res = self._call_agent(order_id, stage, model, payload, max_tokens)
            except Exception as e:  # BadOutput, timeouts, 5xx. Auth, credit, and model-id failures are not retried.
                last = e
                self._ledger(order_id, product_id, stage, run_id, agent=type(self._agent(order_id)).__name__, model=model, label=label,
                             dur=int((time.monotonic() - t0) * 1000), outcome="error", retry=retry, error=redact(f"{type(e).__name__}: {e}"),
                             cost=0.0)
                self._release(order_id, run_id, est)
                if getattr(e, "category", "") in NON_RETRYABLE:
                    break
                self.sleep(min(2.0, 0.2 * 2 ** retry))
                continue
            self._release(order_id, run_id, est)
            self._pend[(order_id, stage)] = (label, res, int((time.monotonic() - t0) * 1000), retry, model)
            return res.output
        raise RuntimeError(f"{stage} failed after retries: {last}")

    def _record_model(self, order_id, product_id, stage, run_id, outcome, sha=None):
        label, res, dur, retry, model = self._pend.pop((order_id, stage))
        self._ledger(order_id, product_id, stage, run_id, agent=type(self._agent(order_id)).__name__, model=model, label=label, tin=res.tokens_in,
                     tout=res.tokens_out, cost=res.cost_usd, dur=dur, outcome=outcome, sha=sha, retry=retry,
                     cost_basis=getattr(res, "cost_basis", "recorded"))
        if self.budget_usd > 0 and self.spent(order_id, run_id) > self.budget_usd:
            raise BudgetExceeded(f"budget exceeded after {stage}: {self.spent(order_id, run_id):.4f} > {self.budget_usd}")

    def _evaluate(self, repo: ProductRepo) -> tuple[bool, str]:
        """The product's own tests. A product with none is not releasable.

        The default command runs those files through the execution boundary (allowlisted environment, audit hook,
        OS resource control when this process can apply it). An injected command is how older unit tests skip pytest;
        it still does not inherit harness credentials. A separate process is not a sandbox; see sandbox.GUARANTEES.
        """
        if not has_tests(repo.path):
            return False, "product shipped no tests"
        try:
            if self.test_command != (sys.executable, "-m", "pytest", "-q"):
                done = run_bounded(list(self.test_command), cwd=str(repo.path), env=scrubbed_env(), timeout=self.test_timeout,
                                   limits=Limits(max_processes=4, memory_bytes=1024 ** 3))
                return done.returncode == 0, (done.stdout + done.stderr)[-1500:]
            result = run_product_tests(repo.path, timeout=self.test_timeout)
        except IsolationUnavailable as e:
            return False, str(e)
        except subprocess.TimeoutExpired:
            return False, "product tests timed out"
        return result.ok, result.output[-1500:]

    # ---------- main ----------
    def run_order(self, order_id: str):
        with self.db.lock:  # atomic claim: only a 'queued' order is ever processed
            claimed = self.db.conn.execute("UPDATE orders SET state='discovering', updated_at=? WHERE order_id=? AND state='queued'",
                                           (utcnow(), order_id)).rowcount == 1
            row = self.db.conn.execute("SELECT kind,payload FROM orders WHERE order_id=?", (order_id,)).fetchone()
        if not claimed or not row:
            return
        kind, payload = row[0], json.loads(row[1])
        product_id = payload.get("product_id") or f"prod-{order_id}"
        run_id = payload.get("run_id")
        logger.info("pipeline_started order_id=%s kind=%s product_id=%s run_id=%s", order_id, kind, product_id, run_id or "-")
        try:
            if self.agent_for:
                self._agents[order_id] = self.agent_for(payload)
                if self.examiner_for:
                    self._examiners[order_id] = self.examiner_for(payload, self._agents[order_id])   # raises GatewayError on a bad/unsupported gateway: order fails cleanly
            self._run(order_id, kind, payload, product_id, run_id)
        except Exception as e:
            self._audit("order_failed", order_id, redact(f"{type(e).__name__}: {e}"))
            self._set_state(order_id, "failed")
        finally:
            self._agents.pop(order_id, None)
            self._examiners.pop(order_id, None)

    def _run(self, order_id, kind, payload, product_id, run_id):
        if not background_world_allowed(payload):
            logger.info("world_discovery_skipped order_id=%s reason=non_https_world_url", order_id)
            self._audit("world_skipped", order_id, "world.mcp_url is not https; background World calls skipped")
            raise RuntimeError("world.mcp_url is not https; background World calls skipped")
        world = self.world_factory(payload) if self.world_factory else self.world
        request_text = str(payload.get("request_text") or payload.get("brief") or payload.get("request") or "")
        prior = self._latest_mold(product_id) if kind == "change" else None
        if kind == "change":
            if not self.registry.active(product_id):
                raise RuntimeError(f"change order for unknown product {product_id}")
            if not prior:
                raise RuntimeError(f"change order for unknown product {product_id}")
        t0 = time.monotonic()
        logger.info("world_discovery_started order_id=%s product_id=%s", order_id, product_id)
        mold = discover(self.db, world, order_id, product_id, request_text, prior, conv_dir=str(Path(self.workdir, "conversations")), sleep=self.sleep)
        logger.info("world_discovery_completed order_id=%s product_id=%s mold_version=%s", order_id, product_id, mold.version)
        errs = mold.validate()
        if errs:
            raise RuntimeError(f"invalid mold: {errs}")
        with self.db.lock:
            self.db.conn.execute("INSERT OR IGNORE INTO molds (product_id,version,body,created_at) VALUES (?,?,?,?)", (product_id, mold.version, mold.to_json(), utcnow()))
        version = f"v{mold.version}"
        self._ledger(order_id, product_id, "DISCOVER", run_id, agent="discovery-engine", dur=int((time.monotonic() - t0) * 1000), outcome="ok",
                     outref=f"mold:{product_id}:{mold.version}")

        self._set_state(order_id, "building")
        repo = ProductRepo(str(Path(self.workdir, "products", product_id)), self.remote_for(product_id))
        repo.init()
        repo.write_files({"mold.json": mold.to_json()})
        repo.commit(f"mold {version}", product_id=product_id, version=version, stage="MOLD", run_id=run_id)

        mold_dict = json.loads(mold.to_json())
        analysis = self._model_stage(order_id, product_id, "ANALYSE", run_id, {"mold": mold_dict, "product_contract": PRODUCT_CONTRACT}, "low")
        self._record_model(order_id, product_id, "ANALYSE", run_id, "ok")
        plan = self._model_stage(order_id, product_id, "PLAN", run_id, {"mold": mold_dict, "analysis": analysis, "product_contract": PRODUCT_CONTRACT}, "high")
        self._record_model(order_id, product_id, "PLAN", run_id, "ok")
        issues = [repo.create_issue(str(t.get("title", "task")), str(t.get("description", ""))) for t in plan["tasks"]] or [repo.create_issue("implement mold")]

        feedback, approved_sha, gate = None, None, None
        for attempt in range(self.max_attempts):
            self._set_state(order_id, "building")
            impl = self._model_stage(order_id, product_id, "IMPLEMENT", run_id, {"mold": mold_dict, "plan": plan, "feedback": feedback, "product_contract": PRODUCT_CONTRACT}, "high")
            repo.write_files(impl["files"])
            repo.write_files({"world_mcp.py": WORLD_MCP_HELPER})  # harness-owned client; builder cannot replace the token handling
            sha = repo.commit(f"implement {version} (attempt {attempt + 1})", product_id=product_id, version=version, stage="IMPLEMENT", issue=issues[0], run_id=run_id)
            self._record_model(order_id, product_id, "IMPLEMENT", run_id, "ok", sha)
            review = self._model_stage(order_id, product_id, "REVIEW", run_id, {"mold": mold_dict, "files": impl["files"]}, "low")
            self._record_model(order_id, product_id, "REVIEW", run_id, "ok" if review["approved"] else "changes_requested", sha)
            t0 = time.monotonic()
            ok, log = self._evaluate(repo)
            self._ledger(order_id, product_id, "EVALUATE", run_id, agent="local-tests", dur=int((time.monotonic() - t0) * 1000),
                         outcome="ok" if ok else "failed", sha=sha, error=None if ok else log)
            if not (review["approved"] and ok):
                feedback = {"review_issues": review["issues"], "own_tests": None if ok else log}
                continue
            self._set_state(order_id, "testing")
            t0 = time.monotonic()
            ex = self._examiners.get(order_id) or self.examiner
            exam_model = getattr(getattr(ex, "source", None), "model", "") or self.models.get("strong", "")
            exam_est, exam_tokens = self._reserve(order_id, run_id, "EXAMINE", exam_model, {"mold": mold_dict})
            if exam_tokens is not None:
                ex.call_max_tokens = exam_tokens
            try:
                results = ex.run(str(repo.path), mold)
            finally:
                self._release(order_id, run_id, exam_est)
            gate = release_gate(mold, results)
            with self.db.lock:
                for r in results:
                    self.db.conn.execute("INSERT INTO verification_records (order_id,product_id,version,check_id,category,passed,run_no,created_at) VALUES (?,?,?,?,?,?,?,?)",
                                         (order_id, product_id, version, r.id, r.category, int(r.passed), r.runs, utcnow()))
            use = getattr(ex, "usage", None) or {}
            with self.db.lock:
                for m in getattr(ex, "mutations", None) or []:
                    self.db.conn.execute("INSERT INTO mutation_records (order_id,product_id,version,file,line,planted_bug,planted,expected,killed,detected_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                         (order_id, product_id, version, m["file"], m["line"], m["planted_bug"], int(m["planted"]), m["expected"], int(m["killed"]), m["detected_by"], utcnow()))
            self._ledger(order_id, product_id, "VERIFY", run_id, agent="independent-examiner", model=use.get("model", ""), tin=use.get("tokens_in", 0),
                         tout=use.get("tokens_out", 0), cost=use.get("cost_usd", 0.0), dur=int((time.monotonic() - t0) * 1000),
                         outcome="approved" if gate.approved else "blocked", sha=sha, error="; ".join(gate.reasons)[:500] or None)
            if self.budget_usd > 0 and self.spent(order_id, run_id) > self.budget_usd:
                raise BudgetExceeded(f"budget exceeded after VERIFY: {self.spent(order_id, run_id):.4f} > {self.budget_usd}")
            if gate.approved:
                approved_sha = sha
                break
            feedback = {"verification": sanitize(results)}  # builders get results only, never check content
        if not approved_sha:
            raise RuntimeError(f"release gate not passed after {self.max_attempts} attempts: {gate.reasons if gate else 'review/tests failing'}")

        self._set_state(order_id, "deploying")
        logger.info("product_deployment_started order_id=%s product_id=%s version=%s", order_id, product_id, version)
        if not self.deployer:
            raise RuntimeError("no deployer configured")
        release_sha = repo.commit(f"release {version}", product_id=product_id, version=version, stage="RELEASE", issue=issues[0], run_id=run_id)
        repo.tag(f"{version}-{order_id}")
        ok, err = repo.push()
        if not ok:
            self._ledger(order_id, product_id, "RELEASE", run_id, agent="release", outcome="push_failed", sha=release_sha, error=err)
            raise RuntimeError(f"git push failed: {err}")
        previous = self.registry.active(product_id)
        bind = getattr(self.deployer, "bind_world", None)
        if bind:
            bind(product_id, payload.get("world") or {})
        try:
            handler, health = self.deployer(product_id, version, str(repo.path))  # starts the new version beside the old one
        except Exception as e:
            self._ledger(order_id, product_id, "RELEASE", run_id, agent="release", outcome="deploy_failed", sha=release_sha, error=str(e)[:500])
            raise RuntimeError(f"deploy failed; previous version still serving: {e}")
        self.registry.register(product_id, version, handler, health)
        if not self.registry.activate(product_id, version):
            getattr(self.deployer, "stop", lambda *a: None)(product_id, version)
            self._ledger(order_id, product_id, "RELEASE", run_id, agent="release", outcome="unhealthy", sha=release_sha, error="new version not healthy; old version kept")
            raise RuntimeError("new version failed health check; previous version still serving")
        getattr(self.deployer, "retire", lambda *a: None)(product_id, {version, *([previous] if previous else [])})
        logger.info("product_deployment_completed order_id=%s product_id=%s version=%s", order_id, product_id, version)
        with self.db.lock:
            self.db.conn.execute("INSERT INTO releases (release_id,product_id,version,commit_sha,repo,simhours_run_id,created_at) VALUES (?,?,?,?,?,?,?)",
                                 (f"{product_id}:{version}", product_id, version, release_sha, repo.remote or str(repo.path), run_id, utcnow()))
        self._ledger(order_id, product_id, "RELEASE", run_id, agent="release", outcome="live", sha=release_sha)
        webhook_url, endpoints = release_urls(self.public_url, product_id)
        if kind != "change" and hasattr(world, "mark_build_complete"):
            rel = {"version": contract_version(version), "product_id": product_id, "commit_sha": release_sha,
                   "notes": f"built by harness; mold v{mold.version}; run {run_id}"}
            remote = https_url(repo.remote)
            if remote:
                rel["repo_url"] = remote
            if webhook_url:
                rel["webhook_url"] = webhook_url
                rel["endpoints"] = endpoints
            logger.info("world_release_started order_id=%s tool=mark_build_complete product_id=%s version=%s", order_id, product_id, version)
            world.mark_build_complete(order_id, rel)
            logger.info("world_release_completed order_id=%s tool=mark_build_complete product_id=%s version=%s", order_id, product_id, version)
            self._audit("build_marked_complete", order_id, f"{product_id} {version}")
        self._set_state(order_id, "live")
        if kind == "change":
            logger.info("world_release_started order_id=%s tool=report_change_live product_id=%s version=%s", order_id, product_id, version)
            world.report_change_live(order_id, product_id, contract_version(version), release_sha, endpoints or None)
            logger.info("world_release_completed order_id=%s tool=report_change_live product_id=%s version=%s", order_id, product_id, version)
            self._audit("change_reported_live", order_id, f"{product_id} {version} {release_sha}")

    def _kind(self, order_id):
        with self.db.lock:
            return self.db.conn.execute("SELECT kind FROM orders WHERE order_id=?", (order_id,)).fetchone()[0]

    def _latest_mold(self, product_id) -> Mold | None:
        with self.db.lock:
            r = self.db.conn.execute("SELECT body FROM molds WHERE product_id=? ORDER BY version DESC LIMIT 1", (product_id,)).fetchone()
        return Mold.from_json(r[0]) if r else None
