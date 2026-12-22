"""Process-wide logging configuration shared by the api and the worker (ADR 0031)."""

import logging
import os
import time
from collections.abc import Iterable
from datetime import datetime

from core.log_redaction import RedactingFilter, install_log_redaction, mask_path_secrets

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

# SAQ logs Enqueuing/Processing/Finished for every job execution, including the
# admission redeliveries that run every 5 s per waiting download: ~520k lines and
# 167 MB/day measured 2026-11-07. Job executions are traced by our own hooks.
SAQ_LOG_LEVEL = logging.WARNING

# A stream is a single key, so eviction drops all of it: keep entries small.
_MSG_MAX = 2000
_EXC_MAX = 6000
_REPEAT_WINDOW_S = 10.0


class IsoFormatter(logging.Formatter):
    """Local time with milliseconds and UTC offset: 2026-11-07T01:34:55.455+08:00."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        return datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds")


def configure_logging() -> None:
    """Configure the root logger once per process. Idempotent."""
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(), format=LOG_FORMAT)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(IsoFormatter(LOG_FORMAT))
    logging.getLogger("saq").setLevel(SAQ_LOG_LEVEL)
    install_log_redaction()


class StdoutLevelFilter(logging.Filter):
    """stdout carries diagnostics only once the trace tier exists (ADR 0031)."""

    def __init__(self, level: int) -> None:
        super().__init__()
        self.level = level

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= self.level


class TraceLogHandler(logging.Handler):
    """Copies records into tr:log; collapses consecutive repeats (journald-style)."""

    _SKIP_LOGGERS = ("core.telemetry",)

    def __init__(self, source: str) -> None:
        super().__init__()
        self.source = source
        self._last_key: tuple | None = None
        self._last_entry: dict = {}
        self._last_at = 0.0
        self._repeats = 0
        self._repeated_ts = 0.0
        self.addFilter(RedactingFilter())

    def _entry(self, record: logging.LogRecord, msg: str) -> dict:
        from core.request_context import current_request_id

        entry = {
            "ts": record.created,
            "level": record.levelname,
            "logger": record.name,
            "src": self.source,
            "msg": mask_path_secrets(msg)[:_MSG_MAX],
            "tpl": mask_path_secrets(str(record.msg))[:200],
            "rid": current_request_id(),
        }
        if record.exc_text:
            # Keep the tail: that is where the raising frame and the error are.
            entry["exc"] = mask_path_secrets(record.exc_text)[-_EXC_MAX:]
        return entry

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.name.startswith(self._SKIP_LOGGERS):
                return
            from core.telemetry import sink

            msg = record.getMessage()
            key = (record.name, record.levelno, msg, record.exc_text)
            now = time.monotonic()
            if key == self._last_key and now - self._last_at < _REPEAT_WINDOW_S:
                self._repeats += 1
                self._last_at = now
                self._repeated_ts = record.created
                return
            if self._repeats:
                summary = {k: v for k, v in self._last_entry.items() if k != "exc"}
                summary.update(ts=self._repeated_ts, msg=f"↑ repeated {self._repeats} times", repeats=self._repeats)
                sink.add("tr:log", summary)
            self._last_key, self._last_at, self._repeats = key, now, 0
            self._last_entry = self._entry(record, msg)
            sink.add("tr:log", self._last_entry)
        except Exception:
            pass


def install_trace_handler(source: str, extra_loggers: Iterable[str] | None = None) -> None:
    """Attach the trace handler and, if telemetry is configured, gate stdout to WARNING+.

    ``extra_loggers`` are loggers that do not propagate to the root (uvicorn).
    ``LOG_STDOUT_LEVEL`` overrides the stdout threshold; empty means the default.
    """
    from core.config import settings

    root = logging.getLogger()
    handler = next((h for h in root.handlers if isinstance(h, TraceLogHandler)), None) or TraceLogHandler(source)
    for target in [root, *(logging.getLogger(name) for name in extra_loggers or ())]:
        if not any(isinstance(h, TraceLogHandler) for h in target.handlers):
            target.addHandler(handler)

    override = os.environ.get("LOG_STDOUT_LEVEL", "").strip().upper()
    if not override and not settings.telemetry_url:
        return  # no trace tier to hold the INFO lines: leave stdout as it is
    level = logging.getLevelName(override or "WARNING")
    threshold = level if isinstance(level, int) else logging.WARNING
    for stream_handler in root.handlers:
        if isinstance(stream_handler, logging.StreamHandler):
            stream_handler.filters = [f for f in stream_handler.filters if not isinstance(f, StdoutLevelFilter)]
            stream_handler.addFilter(StdoutLevelFilter(threshold))
