"""order-service：正常的下单服务，依赖 payment-service。

它自己没有 bug；下游池子泄漏时，它真实地超时、真实地写日志、真实地返回 503。
OpsPilot 要区分"订单服务自身故障"和"下游故障"，就靠这里产生的真实数据。
"""

from __future__ import annotations

import os
import time

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from demo_shop.admin import install_shutdown
from demo_shop.logging_util import log_line

SERVICE = "order-service"
PAYMENT_URL = os.environ.get("DEMO_PAYMENT_URL", "http://127.0.0.1:9101")
PORT = int(os.environ.get("DEMO_ORDER_PORT", "9102"))
PAYMENT_TIMEOUT_S = 1.0
STARTED_AT = time.time()

app = FastAPI(title=SERVICE)
install_shutdown(app, SERVICE)


def _resources() -> tuple[float, float]:
    try:
        import psutil

        proc = psutil.Process(os.getpid())
        return round(proc.cpu_percent(interval=0.0), 1), round(proc.memory_percent(), 1)
    except Exception:
        return 0.0, 0.0


@app.get("/api/v1/orders")
async def create_order():
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=PAYMENT_TIMEOUT_S) as client:
            response = await client.post(f"{PAYMENT_URL}/pay")
        elapsed = int((time.perf_counter() - started) * 1000)
        if response.status_code >= 500:
            log_line(
                SERVICE,
                "ERROR",
                f"GET /api/v1/orders 503 payment returned {response.status_code} "
                f"after {elapsed}ms",
            )
            return JSONResponse(status_code=503, content={"error": "payment failed"})
        return {"ok": True, "order_id": "ORD-1001"}
    except httpx.TimeoutException:
        elapsed = int((time.perf_counter() - started) * 1000)
        log_line(
            SERVICE,
            "ERROR",
            f"GET /api/v1/orders 503 payment call timeout after {elapsed}ms "
            f"(limit {int(PAYMENT_TIMEOUT_S * 1000)}ms)",
        )
        return JSONResponse(status_code=503, content={"error": "payment timeout"})
    except Exception as exc:  # noqa: BLE001
        log_line(SERVICE, "ERROR", f"GET /api/v1/orders 502 {type(exc).__name__}: {exc}")
        return JSONResponse(status_code=502, content={"error": "upstream error"})


@app.get("/status")
async def status():
    cpu, mem = _resources()
    return {
        "service": SERVICE,
        "state": "running",
        "pod_status": "Running",
        "cpu": cpu,
        "mem": mem,
        "uptime_s": int(time.time() - STARTED_AT),
        "restarts": 0,
        "dependencies": ["payment-service"],
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")