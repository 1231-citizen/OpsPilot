"""参数指纹：判断"是不是同一个调用"。

用途有三处：
1. 工具去重（同工具 + 同参数不重复执行）；
2. 审批授权绑定（批准的是"这个参数"的重启，不是任意重启）；
3. 测试断言（复现一次调用）。

归一化规则：递归去掉值为 None 的键、键排序、JSON 紧凑序列化。
这样 `{"service": "order-service"}` 与 `{"service": "order-service", "keyword": null}`
会得到同一个指纹——LLM 传 null 和省略字段是常态。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any


def _normalize(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _normalize(v) for k, v in sorted(value.items()) if v is not None}
    if isinstance(value, list | tuple):
        return [_normalize(v) for v in value]
    if isinstance(value, str):
        return value.strip()
    return value


def args_fingerprint(tool: str, args: Mapping[str, Any]) -> str:
    payload = json.dumps(
        {"tool": tool, "args": _normalize(args)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()
