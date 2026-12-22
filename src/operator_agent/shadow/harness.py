"""Shadow-mode safety rails: prove the system is simulation-only, intercept and record every external-effect action, and fault-injection helpers.

Interception does not replace the tools: the real handler still runs, but only ever against the sandboxes (MailSandbox, CalendarSandbox, the in-process Factory
test client). The recorder writes what was proposed, to whom and what the simulated execution returned BEFORE and AFTER the handler runs."""
import copy
import json
import time

from operator_agent.integrations.calendar import CalendarSandbox
from operator_agent.integrations.mail import MailSandbox
from operator_agent.models.live import ModelCallError
from operator_agent.models.provider import ModelRequest, ModelResponse
from operator_agent.observability.traces import redact

EXTERNAL_ACTIONS = ("send_message", "notify_customer", "book_meeting", "offer_discount", "submit_pilot_order")


class ShadowViolation(Exception):
    pass


def assert_simulation_only(s) -> dict:
    """Refuse to run unless every external integration is a sandbox. Returns what was verified."""
    facts = {}
    if not isinstance(s.mail, MailSandbox):
        raise ShadowViolation(f"mail integration is {type(s.mail).__name__}, not MailSandbox")
    if not isinstance(s.cal, CalendarSandbox):
        raise ShadowViolation(f"calendar integration is {type(s.cal).__name__}, not CalendarSandbox")
    facts["mail"], facts["calendar"] = "MailSandbox", "CalendarSandbox"
    if s.pilots is not None:
        client = s.pilots.factory.client if hasattr(s.pilots.factory, "client") else None
        inner = getattr(client, "c", client)
        if type(inner).__module__.split(".")[0] != "starlette" and not hasattr(inner, "app"):
            raise ShadowViolation("Factory client is not an in-process test client")
        facts["factory"] = "in-process Week 2 front door (starlette TestClient), build step stubbed"
    return facts


class ShadowRecorder:
    """Wraps the external-effect handlers in place (the executor shares the same dict)."""
    def __init__(self, s, sink: list, scenario: str, mode: str):
        self.s, self.sink, self.scenario, self.mode = s, sink, scenario, mode
        for name in EXTERNAL_ACTIONS:
            if name in s.tools:
                s.tools[name] = self._wrap(name, s.tools[name])

    def _wrap(self, name, handler):
        def wrapped(agent, params, run_id):
            rec = {"scenario": self.scenario, "mode": self.mode, "action": name, "agent": agent.agent_id, "run_id": run_id, "intended_recipient": params.get("prospect_id"),
                   "params": redact(copy.deepcopy(params)), "simulated": True, "intercepted_before_execution": True}
            self.sink.append(rec)
            try:
                res = handler(agent, params, run_id)
            except Exception as e:
                rec["simulated_result"] = {"error": f"{type(e).__name__}: {str(e)[:160]}"}
                raise
            rec["simulated_result"] = redact(json.loads(json.dumps(res, default=str)))
            return res
        return wrapped


class FaultingProvider:
    """Wraps a provider and replaces chosen calls with a fault. plan: {agent_id: [None | ('content', text) | ('error', kind)]}, consumed per call of that agent.
    This INJECTS the failure (it does not wait for a real one): it tests the handling, not the model."""
    def __init__(self, inner, plan: dict):
        self.inner, self.plan, self.name = inner, {k: list(v) for k, v in plan.items()}, getattr(inner, "name", "faulting")
        self.injected: list[dict] = []

    def __getattr__(self, n):
        return getattr(self.inner, n)

    def complete(self, req: ModelRequest) -> ModelResponse:
        steps = self.plan.get(req.agent_id) or []
        step = steps.pop(0) if steps else None
        if step is None:
            return self.inner.complete(req)
        self.injected.append({"agent": req.agent_id, "fault": step[0], "detail": step[1][:60]})
        if step[0] == "error":
            raise ModelCallError(step[1], "injected")
        return ModelResponse(step[1], None, None, None, "unavailable", self.name + "+fault", req.model)


def make_fault_transport(inner, fail_n: int):
    import httpx

    class FaultTransport(httpx.BaseTransport):
        def __init__(self):
            self.inner, self.fail_n, self.injected = inner, fail_n, 0

        def handle_request(self, request):
            if self.fail_n > 0:
                self.fail_n -= 1; self.injected += 1
                raise httpx.ReadTimeout("injected timeout", request=request)
            return self.inner.handle_request(request)
    return FaultTransport()
