"""Trace log handler + stdout gating (ADR 0031)."""

import json
import logging
import sys
from unittest.mock import patch

import pytest

from core.config import settings
from core.logging_setup import StdoutLevelFilter, TraceLogHandler, install_trace_handler
from core.request_context import request_id_var


def _record(name="worker", level=logging.INFO, msg="hello %s", args=None, exc_info=None):
    if args is None:
        args = ("x",) if "%s" in msg else ()
    return logging.LogRecord(name, level, __file__, 1, msg, args, exc_info)


def _exc_info(error: Exception):
    try:
        raise error
    except Exception:
        return sys.exc_info()


@pytest.fixture
def isolated_logging(monkeypatch):
    """A root with one stdout-like handler, and a non-propagating logger like uvicorn's."""
    root, uvicorn = logging.getLogger(), logging.getLogger("uvicorn")
    saved = (root.handlers[:], uvicorn.handlers[:], uvicorn.propagate)
    stdout = logging.StreamHandler()
    own = logging.StreamHandler()
    root.handlers, uvicorn.handlers, uvicorn.propagate = [stdout], [own], False
    monkeypatch.setattr(settings, "telemetry_url", "redis://t")
    monkeypatch.delenv("LOG_STDOUT_LEVEL", raising=False)
    yield stdout, own
    root.handlers, uvicorn.handlers, uvicorn.propagate = saved


def _gate(handler) -> list[int]:
    return [f.level for f in handler.filters if isinstance(f, StdoutLevelFilter)]


def test_stdout_filter_keeps_warnings_and_drops_info():
    f = StdoutLevelFilter(logging.WARNING)
    assert f.filter(_record(level=logging.WARNING))
    assert not f.filter(_record(level=logging.INFO))


def test_trace_handler_sends_message_template_and_request_id():
    handler = TraceLogHandler("worker")
    token = request_id_var.set("0123456789abcdef")
    try:
        with patch("core.telemetry.sink.add") as add:
            handler.handle(_record())
    finally:
        request_id_var.reset(token)
    stream, entry = add.call_args.args
    assert stream == "tr:log"
    assert (entry["msg"], entry["tpl"], entry["rid"], entry["src"], entry["level"]) == (
        "hello x",
        "hello %s",
        "0123456789abcdef",
        "worker",
        "INFO",
    )


def test_trace_handler_collapses_repeats_into_one_summary():
    handler = TraceLogHandler("worker")
    with patch("core.telemetry.sink.add") as add:
        for _ in range(5):
            handler.handle(_record(msg="same"))
        handler.handle(_record(msg="different"))
    msgs = [c.args[1]["msg"] for c in add.call_args_list]
    assert msgs == ["same", "↑ repeated 4 times", "different"]


def test_repeat_summary_carries_the_repeated_records_metadata():
    handler = TraceLogHandler("worker")
    with patch("core.telemetry.sink.add") as add:
        for _ in range(3):
            handler.handle(_record(name="a.b", level=logging.ERROR, msg="boom %s", args=(1,)))
        handler.handle(_record(name="other", msg="next", args=()))
    summary = add.call_args_list[1].args[1]
    assert (summary["logger"], summary["level"], summary["tpl"], summary["repeats"]) == ("a.b", "ERROR", "boom %s", 2)
    assert "exc" not in summary


def test_different_tracebacks_under_one_message_are_not_collapsed():
    handler = TraceLogHandler("api")
    with patch("core.telemetry.sink.add") as add:
        for error in (KeyError("first"), ValueError("second")):
            handler.handle(_record(msg="Exception in ASGI application", args=(), exc_info=_exc_info(error)))
    excs = [c.args[1]["exc"] for c in add.call_args_list]
    assert "first" in excs[0] and "second" in excs[1]


def test_trace_handler_caps_message_and_keeps_the_tail_of_the_traceback():
    handler = TraceLogHandler("worker")
    error = RuntimeError("x" * 10_000 + "raising-frame")
    with patch("core.telemetry.sink.add") as add:
        handler.handle(_record(msg="m" * 5000, args=(), exc_info=_exc_info(error)))
    entry = add.call_args.args[1]
    assert len(entry["msg"]) == 2000
    assert len(entry["exc"]) == 6000 and entry["exc"].endswith("raising-frame")


def test_trace_handler_redacts_secrets():
    handler = TraceLogHandler("worker")
    with patch("core.telemetry.sink.add") as add:
        handler.handle(_record(msg="url=%s", args=("redis://:hunter2@redis:6379",)))
    assert "hunter2" not in json.dumps(add.call_args.args[1])


def test_trace_handler_masks_a_share_token_quoted_in_a_message():
    handler = TraceLogHandler("api")
    with patch("core.telemetry.sink.add") as add:
        handler.handle(_record(msg="failed %s", args=("/api/gallery-management/shares/s3cr3t/images/4",)))
    assert "s3cr3t" not in json.dumps(add.call_args.args[1])


def test_trace_handler_ignores_its_own_sink_warnings():
    handler = TraceLogHandler("worker")
    with patch("core.telemetry.sink.add") as add:
        handler.handle(_record(name="core.telemetry", level=logging.WARNING, msg="down", args=()))
    add.assert_not_called()


def test_uvicorn_errors_reach_the_trace_although_uvicorn_does_not_propagate(isolated_logging):
    _, own = isolated_logging
    install_trace_handler("api", extra_loggers=["uvicorn"])
    with patch("core.telemetry.sink.add") as add:
        logging.getLogger("uvicorn.error").error("Exception in ASGI application")
    assert [c.args[1]["logger"] for c in add.call_args_list] == ["uvicorn.error"]
    assert not _gate(own), "uvicorn's own stdout handler is left alone"


def test_installing_twice_attaches_one_handler_per_logger(isolated_logging):
    stdout, _ = isolated_logging
    install_trace_handler("api", extra_loggers=["uvicorn"])
    install_trace_handler("api", extra_loggers=["uvicorn"])
    for name in (None, "uvicorn"):
        assert sum(isinstance(h, TraceLogHandler) for h in logging.getLogger(name).handlers) == 1
    assert _gate(stdout) == [logging.WARNING]


@pytest.mark.parametrize(
    ("value", "level"),
    [(None, logging.WARNING), ("", logging.WARNING), ("info", logging.INFO), ("nonsense", logging.WARNING)],
)
def test_stdout_level_env_empty_or_invalid_means_warning(isolated_logging, monkeypatch, value, level):
    stdout, _ = isolated_logging
    if value is not None:
        monkeypatch.setenv("LOG_STDOUT_LEVEL", value)
    install_trace_handler("worker")
    assert _gate(stdout) == [level]


def test_without_telemetry_stdout_is_not_gated(isolated_logging, monkeypatch):
    stdout, _ = isolated_logging
    monkeypatch.setattr(settings, "telemetry_url", "")
    monkeypatch.setenv("LOG_STDOUT_LEVEL", "")
    install_trace_handler("worker")
    assert _gate(stdout) == []


@pytest.mark.parametrize(
    "path", ["/usr/share/zoneinfo/Asia/Taipei", "/mnt/nfs/shares/album/1.jpg", "/x/sessions/2026-12"]
)
def test_trace_handler_leaves_ordinary_file_paths_alone(path):
    handler = TraceLogHandler("worker")
    with patch("core.telemetry.sink.add") as add:
        handler.handle(_record(msg="cannot read %s", args=(path,)))
    assert add.call_args.args[1]["msg"] == f"cannot read {path}"
