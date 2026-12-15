"""模型工厂：根据配置决定用真实模型还是离线替身。

`LLM_PROVIDER=mock` 时返回规则替身，保证：
- 没有 API Key、没有网络也能完整跑通三个演示场景；
- 测试与 CI 不受模型随机性影响。
"""

from __future__ import annotations

from app.agent.llm.base import LLMClient, LLMError
from app.agent.llm.heuristic import HeuristicLLM
from app.agent.llm.openai_client import OpenAICompatClient
from app.core.config import Settings


def build_llm(settings: Settings, *, force_mock: bool = False) -> LLMClient:
    if force_mock or settings.llm_provider == "mock":
        return HeuristicLLM()

    api_key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else ""
    if not api_key:
        raise LLMError("LLM_PROVIDER 不是 mock，但 LLM_API_KEY 未配置")
    return OpenAICompatClient(
        base_url=settings.llm_base_url,
        api_key=api_key,
        model=settings.llm_model,
        timeout_s=settings.llm_timeout_s,
        max_retries=settings.llm_max_retries,
    )


__all__ = ["LLMClient", "LLMError", "build_llm"]
