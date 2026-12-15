"""OpsPilot —— 基于 LLM 的智能运维故障排查 Agent。"""

from __future__ import annotations

import sys

# fail-fast：给出可执行的提示，而不是让用户对着
# `cannot import name 'UTC' from 'datetime'` 猜原因
if sys.version_info < (3, 11):  # noqa: UP036  # pragma: no cover
    raise SystemExit(
        "OpsPilot 需要 Python 3.11+（当前 {}.{}）。\n"
        "请使用项目虚拟环境运行，例如：\n"
        "  Windows: .venv\\Scripts\\python.exe -m app.cli doctor\n"
        "  Linux/macOS: .venv/bin/python -m app.cli doctor".format(*sys.version_info[:2])
    )

__version__ = "0.1.0"