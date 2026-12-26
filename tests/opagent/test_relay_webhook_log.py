

def test_a_webhook_item_logs_only_business_ids_and_stage_and_is_still_answered_unsupported(caplog):
    import logging
    from operator_agent.relay import OperatorRelay
    r = OperatorRelay("http://x", "k", lambda: {}, client_factory=lambda: None)
    item = {"message_id": "m1", "kind": "webhook", "body": {"type": "delivery.stage", "data": {"lead_id": "p1", "order_id": "o1", "stage": "pilot_ordered", "start_week": "week-2", "secret": "S3CR3T"}}, "webhook_id": "w"}
    with caplog.at_level(logging.INFO, logger="operator_agent.relay"):
        out = r.build_reply(item)
    text = " ".join(rec.getMessage() for rec in caplog.records)
    assert "stage=pilot_ordered" in text and "order_id=o1" in text and "S3CR3T" not in text
    assert out["error"]["code"] == "unsupported"
