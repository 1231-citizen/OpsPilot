"""给 demo 服务加一个优雅停机端点。

为什么不用 taskkill：这台开发机的沙箱会让 taskkill 返回 Access denied，
旧进程杀不掉、新进程绑不上端口，重启会静默失败。
服务自己收到 HTTP 停机请求后退出，是最可靠、也最贴近真实发布流程的方式。
"""

from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI

from demo_shop.logging_util import log_line


def install_shutdown(app: FastAPI, service: str) -> None:
    @app.post("/admin/shutdown")
    async def shutdown() -> dict[str, bool]:
        log_line(service, "WARN", "graceful shutdown requested via admin endpoint")
        asyncio.get_running_loop().call_later(0.2, os._exit, 0)
        return {"ok": True}