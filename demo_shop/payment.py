"""payment-service：一个有真实连接池泄漏 bug 的支付服务。

Bug 在 `/pay?fail=1` 的异常路径：拿走了池子里的连接，但没有归还。
连续 5 次失败后池子归零，后续请求只能等待并最终 503。
这不是写死的状态，是运行期真实累积出来的。
"""

from __future__ import annotations

import asyncio
import os
import time

import uvicorn
from fastapi import FastAPI, HTTPException

from demo_shop.admin import install_shutdown
from demo_shop.logging_util import log_line

SERVICE = "payment-service"
PORT = int(os.environ.get("DEMO_PAYMENT_PORT", "9101"))
POOL_SIZE = 5
STATE = {"free": POOL_SIZE, "leaked": 0}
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


@app.post("/pay")
async def pay(fail: int = 0):
    if STATE["free"] <= 0:
        log_line(SERVICE, "ERROR", f"pool exhausted 0/{POOL_SIZE} free, request waiting")
        await asyncio.sleep(2.0)
        log_line(SERVICE, "ERROR", f"pool exhausted 0/{POOL_SIZE} free, request timed out")
        raise HTTPException(status_code=503, detail="payment pool exhausted")

    STATE["free"] -= 1
    if fail:
        STATE["leaked"] += 1
        # 真正的 bug：异常路径没有把连接还回去
        log_line(
            SERVICE,
            "WARN",
            f"charge declined, connection NOT released, free={STATE['free']}/{POOL_SIZE}",
        )
        raise HTTPException(status_code=500, detail="charge declined")

    await asyncio.sleep(0.02)
    STATE["free"] += 1
    return {"ok": True}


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
        "dependencies": [],
        "pool_free": STATE["free"],
        "pool_size": POOL_SIZE,
        "leaked": STATE["leaked"],
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")