"""真实环境后端：HTTP 探测、真实日志、真实进程重启。

和 `MockEnvironment` 实现同一组方法（services/service_state/api_health/logs/restart），
所以 **工具的代码一行都不用改** —— 这就是当初把"环境"从工具里抽出来的回报。

注意：这些方法是同步的（httpx.Client）。工具在 asyncio 里调用会短暂阻塞事件循环，
演示场景下可接受；生产化应改成 async 并复用连接池。
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from app.core.clock import parse_iso, to_iso, utcnow
from app.tools.base import ToolErrorCode, ToolInvokeError

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "demo_shop" / "runtime"

ORDER_URL = os.environ.get("DEMO_ORDER_URL", "http://127.0.0.1:9102")
PAYMENT_URL = os.environ.get("DEMO_PAYMENT_URL", "http://127.0.0.1:9101")

SERVICE_CONFIG: dict[str, dict[str, Any]] = {
    "order-service": {
        "base_url": ORDER_URL,
        "module": "demo_shop.order",
        "display": "订单服务",
        "dependencies": ["payment-service"],
        "endpoints": [{"method": "GET", "path": "/api/v1/orders"}],
    },
    "payment-service": {
        "base_url": PAYMENT_URL,
        "module": "demo_shop.payment",
        "display": "支付服务",
        "dependencies": [],
        "endpoints": [{"method": "POST", "path": "/pay"}],
    },
}

PROBES_PER_ENDPOINT = 4


class LiveEnvironment:
    def __init__(self) -> None:
        self._client = httpx.Client(timeout=2.0)
        self._restarts: dict[str, int] = {}

    # ---- 元信息 ----
    def services(self) -> list[str]:
        return sorted(SERVICE_CONFIG)

    def now(self):
        return utcnow()

    def _config(self, name: str) -> dict[str, Any]:
        if name not in SERVICE_CONFIG:
            raise ToolInvokeError(
                ToolErrorCode.INVALID_ARGUMENT,
                f"未知服务 {name!r}，可选服务：{', '.join(self.services())}",
                details={"valid_services": self.services()},
            )
        return SERVICE_CONFIG[name]

    def _log_path(self, name: str) -> Path:
        return RUNTIME / f"{name}.log"

    # ---- 服务状态 ----
    def service_state(self, name: str) -> dict[str, Any]:
        config = self._config(name)
        state: dict[str, Any] | None = None
        last_error: Exception | None = None
        for _ in range(2):  # 池子打满时偶发一次读超时，重试一次即可
            try:
                response = self._client.get(f"{config['base_url']}/status", timeout=2.0)
                response.raise_for_status()
                state = response.json()
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                time.sleep(0.3)
        if state is None:
            state = {
                "service": name,
                "state": "unreachable",
                "pod_status": "Down",
                "cpu": 0,
                "mem": 0,
                "uptime_s": 0,
                "restarts": self._restarts.get(name, 0),
                "note": f"{type(last_error).__name__}: {str(last_error)[:80]}",
            }
        state.setdefault("restarts", self._restarts.get(name, 0))
        state["service"] = name
        state["display"] = config["display"]
        state["dependencies"] = list(config["dependencies"])
        state["healthy"] = state.get("state") == "running"
        return state

    # ---- 接口探测 ----
    def api_health(self, service: str, endpoint: str | None = None) -> list[dict[str, Any]]:
        config = self._config(service)
        endpoints = config["endpoints"]
        if endpoint is not None:
            endpoints = [item for item in endpoints if item["path"] == endpoint]
            if not endpoints:
                valid = [item["path"] for item in config["endpoints"]]
                raise ToolInvokeError(
                    ToolErrorCode.NOT_FOUND,
                    f"服务 {service} 没有该接口，可用接口：{', '.join(valid)}",
                    details={"valid_endpoints": valid},
                )

        rows: list[dict[str, Any]] = []
        for item in endpoints:
            url = f"{config['base_url']}{item['path']}"
            latencies: list[float] = []
            statuses: list[int] = []
            errors = 0
            started = time.perf_counter()
            for _ in range(PROBES_PER_ENDPOINT):
                probe_started = time.perf_counter()
                try:
                    response = self._client.request(item["method"], url, timeout=1.5)
                    latencies.append((time.perf_counter() - probe_started) * 1000)
                    statuses.append(response.status_code)
                    if response.status_code >= 500:
                        errors += 1
                except httpx.TimeoutException:
                    latencies.append(1500.0)
                    statuses.append(599)
                    errors += 1
                except Exception:  # noqa: BLE001
                    latencies.append(0.0)
                    statuses.append(0)
                    errors += 1
            elapsed = max(time.perf_counter() - started, 0.001)
            latencies.sort()
            rows.append(
                {
                    "service": service,
                    "endpoint": item["path"],
                    "status": statuses[-1],
                    "p95_ms": round(latencies[max(0, int(len(latencies) * 0.95) - 1)]),
                    "p99_ms": round(latencies[-1]),
                    "error_rate": round(errors / PROBES_PER_ENDPOINT, 3),
                    "rps": round(PROBES_PER_ENDPOINT / elapsed, 1),
                    "probes": PROBES_PER_ENDPOINT,
                }
            )
        return rows

    # ---- 日志 ----
    def logs(
        self,
        service: str,
        *,
        keyword: str | None = None,
        start: Any = None,
        end: Any = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        self._config(service)
        path = self._log_path(service)
        entries: list[dict[str, Any]] = []
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                import json

                try:
                    record = json.loads(line)
                    ts = parse_iso(record["ts"])
                except Exception:  # noqa: BLE001
                    continue
                if start is not None and ts < start:
                    continue
                if end is not None and ts > end:
                    continue
                message = str(record.get("message", ""))
                if keyword and keyword.lower() not in message.lower():
                    continue
                entries.append(
                    {
                        "ts": to_iso(ts),
                        "level": record.get("level", "INFO"),
                        "logger": record.get("logger", "-"),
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

    # ---- 真实重启 ----
    def restart(self, name: str) -> dict[str, Any]:
        config = self._config(name)
        previous = self.service_state(name)["state"]
        self._kill(name)
        self._spawn(name, config["module"])
        if not self._wait_healthy(config["base_url"], timeout=15.0):
            raise ToolInvokeError(
                ToolErrorCode.INTERNAL, f"{name} 重启后 15 秒内未恢复健康"
            )
        self._restarts[name] = self._restarts.get(name, 0) + 1
        return {
            "service": name,
            "previous_state": previous,
            "restarted_at": to_iso(utcnow()),
            "verify_after_s": 0,
        }

    # ---- 进程管理 ----
    def _pid_path(self, name: str) -> Path:
        return RUNTIME / f"{name}.pid"

    def _kill(self, name: str) -> None:
        """优先走优雅停机：沙箱下 taskkill 可能 Access denied，旧进程不死会占端口。"""
        config = SERVICE_CONFIG[name]
        try:
            self._client.post(f"{config['base_url']}/admin/shutdown", timeout=1.0)
        except Exception:  # noqa: BLE001
            pass
        # 等端口释放（最多 5 秒），否则新进程会绑定失败
        deadline = time.time() + 5.0
        while time.time() < deadline:
            try:
                if self._client.get(f"{config['base_url']}/status", timeout=0.3).status_code != 200:
                    break
            except Exception:  # noqa: BLE001
                break
            time.sleep(0.2)
        self._pid_path(name).unlink(missing_ok=True)
        time.sleep(0.2)

    def _spawn(self, name: str, module: str) -> None:
        RUNTIME.mkdir(parents=True, exist_ok=True)
        log_handle = (RUNTIME / f"{name}.log").open("a", encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        process = subprocess.Popen(
            [os.sys.executable, "-m", module],
            cwd=str(ROOT),
            stdout=log_handle,
            stderr=log_handle,
            env=env,
        )
        self._pid_path(name).write_text(str(process.pid))

    def _wait_healthy(self, base_url: str, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self._client.get(f"{base_url}/status", timeout=0.5).status_code == 200:
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.2)
        return False