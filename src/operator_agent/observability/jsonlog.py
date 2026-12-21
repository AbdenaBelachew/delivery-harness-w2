"""Structured JSON logging with secret redaction (same patterns as traces). One JSON object per line."""
import json
import logging
import sys
from operator_agent.observability.traces import redact


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        d = {"ts": self.formatTime(r, "%Y-%m-%dT%H:%M:%S"), "level": r.levelname, "logger": r.name, "msg": redact(r.getMessage())}
        extra = getattr(r, "fields", None)
        if extra:
            d.update(redact(extra))
        if r.exc_info:
            d["exc"] = redact(self.formatException(r.exc_info))
        return json.dumps(d, sort_keys=True, default=str)


def setup_logging(level: str = "INFO", stream=None) -> logging.Logger:
    log = logging.getLogger("operator_agent")
    log.handlers.clear()
    h = logging.StreamHandler(stream or sys.stderr)
    h.setFormatter(JsonFormatter())
    log.addHandler(h); log.setLevel(level); log.propagate = False
    return log
