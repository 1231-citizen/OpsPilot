"""Windows 控制台编码修正。

现象：PowerShell 7 把原生程序输出按 UTF-8 解码，但 Python 在 `chcp 936` 的
控制台上默认用 gbk 写 stdout，中文变成 `[����]`。

做法：把控制台代码页切到 65001，并把 stdout/stderr 重设为 UTF-8。
只在 windows 生效；重定向/管道场景下 SetConsoleOutputCP 无害。
"""

from __future__ import annotations

import sys


def ensure_utf8_console() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:  # pragma: no cover - 非控制台进程（服务/重定向）忽略
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:  # pragma: no cover
            pass