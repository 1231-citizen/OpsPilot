from __future__ import annotations

import io
import json
import logging

from app.core.context import request_id_var, task_id_var
from app.core.logging import JsonFormatter


def _capture(logger_name: str) -> tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(logger_name)
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger, stream


def _payload(stream: io.StringIO) -> dict:
    return json.loads(stream.getvalue().strip().splitlines()[-1])


def test_redacts_sensitive_keys_recursively() -> None:
    logger, stream = _capture("test.logging.redact")
    logger.info(
        "call model",
        extra={
            "event": "llm.call",
            "api_key": "test-123456",
            "nested": {"authorization": "Bearer abc", "model": "deepseek-chat"},
            "items": [{"token": "t0k3n"}],
        },
    )
    payload = _payload(stream)
    assert payload["api_key"] == "***"
    assert payload["nested"]["authorization"] == "***"
    assert payload["nested"]["model"] == "deepseek-chat"
    assert payload["items"][0]["token"] == "***"
    assert "test-123456" not in stream.getvalue()


def test_injects_contextvars() -> None:
    logger, stream = _capture("test.logging.context")
    rid_token = request_id_var.set("req_ctx")
    tid_token = task_id_var.set("01JTASK")
    try:
        logger.info("inside task", extra={"event": "node.start", "node": "plan"})
    finally:
        request_id_var.reset(rid_token)
        task_id_var.reset(tid_token)

    payload = _payload(stream)
    assert payload["request_id"] == "req_ctx"
    assert payload["task_id"] == "01JTASK"
    assert payload["node"] == "plan"
    assert payload["event"] == "node.start"
    assert payload["level"] == "INFO"
    assert payload["ts"].endswith("Z")


def test_unserializable_extra_does_not_crash() -> None:
    logger, stream = _capture("test.logging.weird")

    class Weird:
        def __repr__(self) -> str:
            return "<Weird>"

    logger.info("x", extra={"obj": Weird()})
    assert "Weird" in stream.getvalue()
