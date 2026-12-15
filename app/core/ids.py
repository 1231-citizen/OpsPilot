"""ID 生成：ULID（26 字符，按时间字典序递增）。

为什么不用 uuid4：
- 任务列表要按创建时间排序，uuid4 无序，只能靠额外索引列；
- ULID 前 10 字符是毫秒时间戳，`ORDER BY id` 等价于 `ORDER BY created_at`，
  分页时游标就是 id 本身，不用复合游标。

为什么不用 uuid7：
- 标准库没有；自己实现 ULID 只需 20 行，零依赖。
"""

from __future__ import annotations

import os
import time

CROCKFORD32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(CROCKFORD32[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_ulid() -> str:
    """48bit 毫秒时间戳(10 chars) + 80bit 随机数(16 chars)。"""
    ts = _encode(int(time.time() * 1000), 10)
    entropy = _encode(int.from_bytes(os.urandom(10), "big"), 16)
    return ts + entropy


def new_request_id() -> str:
    """HTTP 请求 ID：短、可读、够唯一。"""
    return "req_" + os.urandom(6).hex()


def new_id(prefix: str) -> str:
    """带业务前缀的短 ID，如 `tc_`（tool call）、`ap_`（approval）。"""
    return f"{prefix}_{os.urandom(8).hex()}"
