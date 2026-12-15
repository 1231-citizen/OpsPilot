"""错误归因：把一段错误文本变成结构化判断。

P3 提供**规则版** `RuleErrorAnalyzer`：离线、确定、可测。
P4 把 LLM 版实现同一个 `ErrorAnalyzer` 协议注入进来即可，
`analyze_error` 工具本身一行都不用改——这就是"依赖协议而不是依赖实现"。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from app.core.enums import FaultType


class ErrorAnalyzer(Protocol):
    async def analyze(self, *, service: str | None, text: str) -> dict[str, Any]:
        """返回 {category, fault_type, layer, confidence, matched_keywords, suggestion}。"""
        ...


@dataclass(frozen=True, slots=True)
class _Rule:
    category: str
    fault_type: FaultType
    layer: str
    suggestion: str
    keywords: tuple[str, ...]


RULES: tuple[_Rule, ...] = (
    _Rule(
        "OOM",
        FaultType.RESOURCE_PRESSURE,
        "应用进程内存",
        "堆内存溢出：先看堆 dump 与近期变更，必要时扩容或回滚；重启只能临时缓解",
        ("outofmemoryerror", "java heap space", "oom", "killed process", "memory limit exceeded"),
    ),
    _Rule(
        "DOWNSTREAM_TIMEOUT",
        FaultType.LATENCY,
        "下游依赖/网络",
        "下游调用超时：检查对端连接池、超时与重试配置，必要时加熔断与降级",
        ("i/o timeout", "timeout", "deadline exceeded", "context deadline", "read timed out"),
    ),
    _Rule(
        "CONNECTION_POOL",
        FaultType.RESOURCE_PRESSURE,
        "数据库/HTTP 连接池",
        "连接池耗尽：核对连接泄漏、慢查询与池大小，优先修泄漏而非盲目扩容",
        (
            "connection pool exhausted",
            "too many connections",
            "pool exhausted",
            "connection is not available",
        ),
    ),
    _Rule(
        "CONNECTION_REFUSED",
        FaultType.UNAVAILABLE,
        "目标服务/端口",
        "连接被拒绝：确认目标进程存活、端口监听与安全组/网络策略",
        ("connection refused", "no route to host", "connection reset by peer"),
    ),
    _Rule(
        "DISK",
        FaultType.RESOURCE_PRESSURE,
        "宿主机磁盘",
        "磁盘耗尽：清理日志/临时文件并配置轮转，警惕写满导致进程不可用",
        ("no space left", "disk full", "read-only file system"),
    ),
    _Rule(
        "LOCK",
        FaultType.ERROR_5XX,
        "数据库锁",
        "锁冲突：定位长事务与锁等待链路，避免在热点行上做批量更新",
        ("deadlock", "lock wait timeout", "could not obtain lock"),
    ),
    _Rule(
        "GC_PAUSE",
        FaultType.RESOURCE_PRESSURE,
        "JVM GC",
        "GC 停顿过长：检查堆大小与对象分配速率，考虑分代参数与内存泄漏排查",
        ("full gc", "gc pause", "stop-the-world"),
    ),
)


class RuleErrorAnalyzer:
    async def analyze(self, *, service: str | None, text: str) -> dict[str, Any]:
        lowered = text.lower()
        scored: list[tuple[int, _Rule, list[str]]] = []
        for rule in RULES:
            hits = [kw for kw in rule.keywords if kw in lowered]
            if hits:
                scored.append((len(hits), rule, hits))

        if not scored:
            return {
                "service": service,
                "category": "UNKNOWN",
                "fault_type": FaultType.UNKNOWN.value,
                "layer": "未知",
                "confidence": 0.2,
                "matched_keywords": [],
                "suggestion": "错误文本未命中已知模式，建议扩大日志窗口或补充上下文后再判断",
                "source": "rule",
            }

        scored.sort(key=lambda item: item[0], reverse=True)
        hits_count, rule, keywords = scored[0]
        return {
            "service": service,
            "category": rule.category,
            "fault_type": rule.fault_type.value,
            "layer": rule.layer,
            "confidence": round(min(0.95, 0.5 + 0.15 * hits_count), 2),
            "matched_keywords": keywords,
            "suggestion": rule.suggestion,
            "source": "rule",
        }
