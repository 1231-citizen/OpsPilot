"""写真实日志：一行一个 JSON，落在 demo_shop/runtime/<service>.log。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent / "runtime"


def log_line(service: str, level: str, message: str, logger: str = "app") -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    payload = {"ts": ts, "level": level, "logger": logger, "message": message}
    with (RUNTIME / f"{service}.log").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")