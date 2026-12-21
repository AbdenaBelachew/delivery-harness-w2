"""Owner decisions entry point: records the decision (audit trail) and publishes the event the scheduler acts on."""
class OwnerConsole:
    def __init__(self, policy, bus):
        self.policy, self.bus = policy, bus

    def decide(self, approval_id: str, approve: bool, reason: str = "", by: str = "owner") -> str:
        st = self.policy.decide(approval_id, approve, by, reason)
        if st == "approved":
            self.bus.publish("owner_approval", {"approval_id": approval_id}, f"approval:{approval_id}")
        elif st == "rejected":
            self.bus.publish("owner_rejection", {"approval_id": approval_id, "reason": reason}, f"rejection:{approval_id}")
        return st

    def pending(self) -> list[dict]:
        return [dict(approval_id=r[0], action=r[1], requested_by=r[2], expires_at=r[3]) for r in self.policy.db.all("SELECT approval_id, action_type, requested_by, expires_at FROM op_approvals WHERE status='pending' ORDER BY requested_at")]
