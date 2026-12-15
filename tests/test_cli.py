"""CLI 的 P3 验收入口：`tools` 列清单、`tool` 直调。"""

from __future__ import annotations

import json


def test_cli_lists_tools(capsys) -> None:
    from app.cli import main

    assert main(["tools"]) == 0
    out = capsys.readouterr().out
    assert "check_service_status" in out
    assert "restart_service" in out
    assert "destructive" in out


def test_cli_tools_json_schema(capsys) -> None:
    from app.cli import main

    assert main(["tools", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 6
    assert payload[0]["type"] == "function"


def test_cli_invokes_tool(capsys) -> None:
    from app.cli import main

    code = main(["tool", "check_service_status", "--args", '{"service":"order-service"}'])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["cpu"] == 42


def test_cli_destructive_needs_approve(capsys) -> None:
    from app.cli import main

    code = main(
        [
            "tool",
            "restart_service",
            "--args",
            '{"service":"order-service","reason":"健康检查连续失败"}',
        ]
    )
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "REJECTED"


def test_cli_destructive_with_approve_flag(capsys) -> None:
    from app.cli import main

    code = main(
        [
            "tool",
            "restart_service",
            "--args",
            '{"service":"order-service","reason":"健康检查连续失败"}',
            "--approve",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["service"] == "order-service"


def test_cli_rejects_bad_json(capsys) -> None:
    from app.cli import main

    assert main(["tool", "check_service_status", "--args", "{oops"]) == 2
    assert "JSON" in capsys.readouterr().err
