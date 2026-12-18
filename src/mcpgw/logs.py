"""JSON log lines on standard output, one per event.

Why this exists: standard output is the full record of every call (ADR section
17) and every log system can read JSON lines. Alerts are log lines with
``level=alert`` (section 15). The HTTP library's request log is switched off,
because it prints addresses that can carry secrets (section 21).
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

ALERT = 45
logging.addLevelName(ALERT, "ALERT")

_RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """Formats a record as one JSON object. Extra fields passed with ``extra=`` are kept."""

    def format(self, record: logging.LogRecord) -> str:
        """Render the record as a single JSON line."""
        line: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED and not key.startswith("_"):
                line[key] = value
        if record.exc_info:
            line["error"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def setup_logging(level: str = "INFO") -> None:
    """Send all logs to standard output as JSON and quiet noisy libraries."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in (
        "httpx",
        "httpx2",
        "httpcore",
        "httpcore2",
        "uvicorn.access",
        "mcp",
        "fastmcp",
        "sse_starlette",
        "sqlalchemy.engine",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # uvicorn installs its own handlers; route them through ours.
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True


def alert(kind: str, message: str, **fields: Any) -> None:
    """Raise an alert: a log line with ``level=alert`` that monitoring can match on.

    ``kind`` is a fixed word from our code. It is in the log line and labels
    the ``mcpgw_alerts_total`` metric, so alerts can be counted without
    reading their text.
    """
    from mcpgw import telemetry

    telemetry.alerted(kind)
    logging.getLogger("mcpgw.alert").log(ALERT, message, extra={"kind": kind, **fields})
