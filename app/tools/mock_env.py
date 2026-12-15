"""可变的模拟运维环境。

为什么不做成"一堆静态 JSON 直接读"：
1. `restart_service` 必须能改变环境（否则"动作 → 验证"闭环演示不出来）；
2. 测试需要控制时间（注入 `clock`，3 秒重启窗口可瞬间跳过）；
3. 场景切换要隔离（`reset()` 深拷贝，用例之间不串状态）。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.core.clock import to_iso, utcnow
from app.tools.base import ToolErrorCode, ToolInvokeError

DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"
RESTART_WINDOW_S = 3.0
RESTART_BASELINE: dict[str, Any] = {"cpu": 28, "mem": 35, "uptime_s": 0}
DEFAULT_STATUS = {
    "state": "running",
    "cpu": 20,
    "mem": 30,
    "restarts": 0,
    "uptime_s": 3600,
    "pod_status": "Running",
}


class UnknownServiceError(ToolInvokeError):
    def __init__(self, name: str, valid: list[str]) -> None:
        super().__init__(
            ToolErrorCode.INVALID_ARGUMENT,
            f"未知服务 {name!r}，可选服务：{', '.join(valid)}",
            details={"valid_services": valid},
        )


class UnknownEndpointError(ToolInvokeError):
    def __init__(self, service: str, valid: list[str]) -> None:
        super().__init__(
            ToolErrorCode.NOT_FOUND,
            f"服务 {service} 没有该接口的指标，可用接口：{', '.join(valid) or '(无)'}",
            details={"valid_endpoints": valid},
        )


class MockEnvironment:
    def __init__(
        self,
        scenario: str = "s1_api_error",
        *,
        data_dir: Path | str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self._clock = clock or utcnow
        self._catalog: dict[str, dict[str, Any]] = json.loads(
            (self._data_dir / "services.json").read_text(encoding="utf-8")
        )
        self._scenarios: dict[str, dict[str, Any]] = json.loads(
            (self._data_dir / "scenarios.json").read_text(encoding="utf-8")
        )
        self._log_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.scenario = ""
        self._services: dict[str, dict[str, Any]] = {}
        self._apis: list[dict[str, Any]] = []
        self._restarts: dict[str, dict[str, Any]] = {}
        self.reset(scenario)

    # ---- 场景 ----
    def reset(self, scenario: str) -> None:
        if scenario not in self._scenarios:
            raise ValueError(
                f"未知场景 {scenario!r}，可用：{', '.join(sorted(self._scenarios))}"
            )
        self.scenario = scenario
        spec = self._scenarios[scenario]
        self._services = json.loads(json.dumps(spec.get("services", {})))
        self._apis = json.loads(json.dumps(spec.get("apis", [])))
        self._restarts.clear()

    def scenario_meta(self) -> dict[str, Any]:
        spec = self._scenarios[self.scenario]
        return {
            "scenario": self.scenario,
            "title": spec.get("title", ""),
            "description": spec.get("description", ""),
        }

    def now(self) -> datetime:
        return self._clock()

    # ---- 服务 ----
    def services(self) -> list[str]:
        return sorted(self._catalog)

    def catalog_entry(self, name: str) -> dict[str, Any]:
        if name not in self._catalog:
            raise UnknownServiceError(name, self.services())
        entry = dict(self._catalog[name])
        entry["service"] = name
        return entry

    def service_state(self, name: str) -> dict[str, Any]:
        if name not in self._catalog:
            raise UnknownServiceError(name, self.services())
        base = self._services.get(name)
        if base is None:
            self._services[name] = dict(DEFAULT_STATUS)
            base = self._services[name]

        state: dict[str, Any] = dict(base)
        restart = self._restarts.get(name)
        if restart is not None:
            elapsed = (self.now() - restart["at_dt"]).total_seconds()
            if elapsed < RESTART_WINDOW_S:
                state.update(
                    {
                        "state": "restarting",
                        "pod_status": "Terminating",
                        "cpu": 0,
                        "mem": 0,
                        "restart_remaining_s": round(RESTART_WINDOW_S - elapsed, 1),
                    }
                )
            else:
                state.update(RESTART_BASELINE)
                state["restarts"] = int(base.get("restarts", 0)) + 1
                state["state"] = "running"
                state["pod_status"] = "Running"
                state["restarted_at"] = restart["at"]
                # 重启后旧故障备注不再成立
                state.pop("note", None)

        state["service"] = name
        state["display"] = self._catalog[name]["display"]
        state["dependencies"] = list(self._catalog[name].get("dependencies", []))
        state["healthy"] = state.get("state") == "running" and state.get("pod_status") == "Running"
        return state

    def _restart_completed(self, name: str) -> bool:
        info = self._restarts.get(name)
        if info is None:
            return False
        elapsed = (self.now() - info["at_dt"]).total_seconds()
        return elapsed >= RESTART_WINDOW_S

    def restart(self, name: str) -> dict[str, Any]:
        if name not in self._catalog:
            raise UnknownServiceError(name, self.services())
        previous = self.service_state(name)["state"]
        now = self.now()
        existing = self._restarts.get(name)
        if existing and (now - existing["at_dt"]).total_seconds() < RESTART_WINDOW_S:
            raise ToolInvokeError(
                ToolErrorCode.CONFLICT,
                f"服务 {name} 正在重启中，请等待 {RESTART_WINDOW_S:.0f} 秒后再操作",
            )
        self._restarts[name] = {"at": to_iso(now), "at_dt": now}
        return {
            "service": name,
            "previous_state": previous,
            "restarted_at": to_iso(now),
            "verify_after_s": RESTART_WINDOW_S,
        }

    # ---- API 指标 ----
    def api_health(self, service: str, endpoint: str | None = None) -> list[dict[str, Any]]:
        if service not in self._catalog:
            raise UnknownServiceError(service, self.services())
        rows = [row for row in self._apis if row["service"] == service]
        if not rows:
            raise UnknownEndpointError(service, [])
        if self._restart_completed(service):
            # 重启后接口恢复：否则"状态 running + 接口 502"会自相矛盾，
            # 演示场景也无法得到"重启→验证→恢复"的闭环
            rows = [self._healed_row(row) for row in rows]
        if endpoint is None:
            return rows
        rows = [self._healed_row(row) for row in rows] if self._restart_completed(service) else rows
        matched = [row for row in rows if row["endpoint"] == endpoint]
        if not matched:
            raise UnknownEndpointError(service, [row["endpoint"] for row in rows])
        return matched

    @staticmethod
    def _healed_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "status": 200,
            "p95_ms": 90,
            "p99_ms": 150,
            "error_rate": 0.01,
            "rps": max(int(row.get("rps", 0)), 60),
            "healed_after_restart": True,
        }

    # ---- 日志 ----
    def logs(
        self,
        service: str,
        *,
        keyword: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        if service not in self._catalog:
            raise UnknownServiceError(service, self.services())
        now = self.now()
        if self._restart_completed(service):
            return {
                "service": service,
                "keyword": keyword,
                "total_matched": 0,
                "truncated": False,
                "entries": [],
                "note": "服务已重启，历史日志已轮转",
            }
        entries: list[dict[str, Any]] = []
        kw = keyword.lower() if keyword else None
        for raw in self._load_logs(service):
            ts = now - timedelta(seconds=float(raw["offset_s"]))
            if start is not None and ts < start:
                continue
            if end is not None and ts > end:
                continue
            message = str(raw["message"])
            if kw and kw not in message.lower():
                continue
            entries.append(
                {
                    "ts": to_iso(ts),
                    "level": raw.get("level", "INFO"),
                    "logger": raw.get("logger", "-"),
                    "message": message,
                }
            )
        entries.sort(key=lambda item: item["ts"], reverse=True)
        total = len(entries)
        return {
            "service": service,
            "keyword": keyword,
            "total_matched": total,
            "truncated": total > limit,
            "entries": entries[:limit],
        }

    def _load_logs(self, service: str) -> list[dict[str, Any]]:
        key = (self.scenario, service)
        if key in self._log_cache:
            return self._log_cache[key]
        path = self._data_dir / "logs" / self.scenario / f"{service}.jsonl"
        rows: list[dict[str, Any]] = []
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        self._log_cache[key] = rows
        return rows
