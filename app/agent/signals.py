"""关键词信号：把中文故障描述映射成服务与故障类型。

用途：
- 规则替身模型（离线演示）；
- 真实模型不可用时的降级理解；
- 测试里构造状态。

**它不是理解能力的全部**：真实模型能处理"昨天改完配置之后订单就变慢了"
这类隐含因果，关键词表做不到——所以它只做兜底。
"""

from __future__ import annotations

SERVICE_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("订单", "order"), "order-service"),
    (("支付", "payment"), "payment-service"),
    (("库存", "inventory"), "inventory-service"),
    (("用户", "user"), "user-service"),
    (("网关", "gateway"), "gateway"),
)

FAULT_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("超时", "timeout", "很慢", "延迟", "变慢"), "LATENCY"),
    (("500", "5xx", "报错", "错误", "失败"), "ERROR_5XX"),
    (("无法访问", "不可用", "挂了", "宕机", "访问不了"), "UNAVAILABLE"),
    (("内存", "oom", "cpu", "磁盘"), "RESOURCE_PRESSURE"),
)


def detect(query: str) -> tuple[str | None, str, list[str]]:
    """返回 (service, fault_type, symptoms)。识别不出服务时 service 为 None。"""
    lowered = query.lower()
    service: str | None = None
    for keywords, name in SERVICE_KEYWORDS:
        if any(word in lowered for word in keywords):
            service = name
            break
    fault = "UNKNOWN"
    for keywords, value in FAULT_KEYWORDS:
        if any(word in lowered for word in keywords):
            fault = value
            break
    symptoms = [query.strip()] if query.strip() else []
    return service, fault, symptoms


# 中文/简称 → 服务 id。真实模型经常把 "order-service" 写成 "订单服务"，
# 直接判为未知服务会导致任务走到"需要补充信息"分支，必须归一化。
SERVICE_ALIASES: dict[str, str] = {
    "订单": "order-service",
    "订单服务": "order-service",
    "支付": "payment-service",
    "支付服务": "payment-service",
    "库存": "inventory-service",
    "库存服务": "inventory-service",
    "用户": "user-service",
    "用户服务": "user-service",
    "网关": "gateway",
    "api网关": "gateway",
}


def resolve_service(raw: str | None, services: list[str]) -> str | None:
    if not raw:
        return None
    name = str(raw).strip()
    if name in services:
        return name
    lowered = name.lower()
    if lowered in services:
        return lowered
    for alias, service_id in SERVICE_ALIASES.items():
        if (alias in name or alias in lowered) and service_id in services:
            return service_id
    # 去掉 -service 后缀再比一次（order / order-service）
    for service_id in services:
        if service_id.split("-")[0] == lowered:
            return service_id
    return None
