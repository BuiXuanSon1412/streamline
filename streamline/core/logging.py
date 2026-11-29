"""Structured JSON logging with a per-request id."""

import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Attributes passed through `extra=` that are copied into the JSON record.
EXTRA_FIELDS = ("method", "path", "status", "duration_ms")


# The last line of defence: nothing shaped like a stream key is written, wherever it
# came from, and WebSocket query strings (which the server logs) are dropped.
REDACTIONS = (
    (re.compile(r"sk_[A-Za-z0-9_-]{20,}"), "sk_[redacted]"),
    (re.compile(r'(WebSocket /[^?"\\ ]*)\?[^"\\ ]*'), r"\1?[redacted]"),
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if request_id := request_id_var.get():
            data["request_id"] = request_id
        for field in EXTRA_FIELDS:
            if field in record.__dict__:
                data[field] = record.__dict__[field]
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        line = json.dumps(data, default=str)
        for pattern, replacement in REDACTIONS:
            line = pattern.sub(replacement, line)
        return line
