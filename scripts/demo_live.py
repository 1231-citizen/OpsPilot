"""真机演示：真实服务、真实故障、真实排查、真实修复。

与 `python -m app.cli run --scenario s1` 的区别：
- 故障不是 JSON 里写着的，是 payment-service 的连接池泄漏，运行期真实累积；
- 工具真的发 HTTP、真的读日志、真的重启进程；
- 每次运行自动选空闲端口，避免上一次的残留进程干扰。

用法：
    python scripts/demo_live.py              # 真实模型
    python scripts/demo_live.py --model mock # 离线规则替身（不花 token）
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "demo_shop" / "runtime"
PY = sys.executable


def free_ports(count: int = 2) -> list[int]:
    sockets = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sockets.append(sock)
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def wait_healthy(base_url: str, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base_url}/status", timeout=0.5).status_code == 200:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    return False


def shutdown(base_url: str) -> None:
    """优雅停机并等端口释放；服务不认识这个端点时直接跳过。"""
    try:
        httpx.post(f"{base_url}/admin/shutdown", timeout=1.0)
    except Exception:  # noqa: BLE001
        return
    deadline = time.time() + 5.0
    while time.time() < deadline:
        try:
            if httpx.get(f"{base_url}/status", timeout=0.3).status_code != 200:
                return
        except Exception:  # noqa: BLE001
            return
        time.sleep(0.2)


def spawn(module: str, name: str, env: dict[str, str]) -> subprocess.Popen:
    log_handle = (RUNTIME / f"{name}.log").open("a", encoding="utf-8")
    process = subprocess.Popen(
        [PY, "-m", module],
        cwd=str(ROOT),
        stdout=log_handle,
        stderr=log_handle,
        env=env,
    )
    (RUNTIME / f"{name}.pid").write_text(str(process.pid))
    return process


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsPilot 真机演示")
    parser.add_argument("--model", choices=["real", "mock"], default="real")
    parser.add_argument(
        "--query", default="订单服务最近下单经常失败，接口返回 503，帮我排查一下"
    )
    args = parser.parse_args()

    ports = free_ports()
    payment_port, order_port = ports
    payment_url = f"http://127.0.0.1:{payment_port}"
    order_url = f"http://127.0.0.1:{order_port}"
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "PYTHONUTF8": "1",
        "DEMO_PAYMENT_PORT": str(payment_port),
        "DEMO_ORDER_PORT": str(order_port),
        "DEMO_PAYMENT_URL": payment_url,
        "DEMO_ORDER_URL": order_url,
    }

    shutil.rmtree(RUNTIME, ignore_errors=True)
    RUNTIME.mkdir(parents=True, exist_ok=True)

    try:
        spawn("demo_shop.payment", "payment-service", env)
        if not wait_healthy(payment_url):
            print("[error] payment-service 启动失败", file=sys.stderr)
            return 1
        spawn("demo_shop.order", "order-service", env)
        if not wait_healthy(order_url):
            print("[error] order-service 启动失败", file=sys.stderr)
            return 1
        print(f"[setup] payment={payment_url}  order={order_url}  已就绪")

        # 真实故障：异常路径拿走连接不归还
        for _ in range(5):
            httpx.post(f"{payment_url}/pay?fail=1", timeout=3.0)
        status = httpx.get(f"{payment_url}/status", timeout=2.0).json()
        print(
            f"[fault] 连续 5 次支付失败后：pool_free={status['pool_free']}/{status['pool_size']}，"
            f"leaked={status['leaked']}（真实泄漏，非预置数据）"
        )
        probe = httpx.get(f"{order_url}/api/v1/orders", timeout=5.0)
        print(f"[fault] order-service /api/v1/orders -> {probe.status_code}（真实用户请求失败）")

        command = [PY, "-m", "app.cli", "run", args.query, "--live", "--approve"]
        if args.model == "real":
            command.append("--real")
        print(f"[agent] 开始排查（{'deepseek' if args.model == 'real' else 'mock 规则替身'}）...")
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        if completed.returncode != 0:
            print(completed.stderr[-2000:], file=sys.stderr)
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            print("[error] Agent 输出不可解析：", completed.stdout[:1500], file=sys.stderr)
            return 1

        report = payload.get("report") or {}
        print("\n[agent 结论]")
        print("  root_cause :", report.get("root_cause"))
        print("  confidence :", report.get("confidence"), "| status:", report.get("status"))
        print("  evidence   :")
        for item in report.get("evidence") or []:
            print("    -", item)
        print("  suggestions:")
        for item in report.get("recommendations") or []:
            print("    -", item)
        if payload.get("approval"):
            print("  approval   :", payload["approval"])

        after = httpx.get(f"{order_url}/api/v1/orders", timeout=5.0)
        print(f"\n[verify] 排查结束后 order-service /api/v1/orders -> {after.status_code}")

        if after.status_code >= 500:
            print("[operator] 按 Agent 建议重启 payment-service（人为执行修复）...")
            shutdown(payment_url)
            spawn("demo_shop.payment", "payment-service", env)
            wait_healthy(payment_url)
            fixed = httpx.get(f"{order_url}/api/v1/orders", timeout=5.0)
            print(f"[verify] 应用建议后 order-service /api/v1/orders -> {fixed.status_code}")
        return 0
    finally:
        shutdown(order_url)
        shutdown(payment_url)


if __name__ == "__main__":
    sys.exit(main())