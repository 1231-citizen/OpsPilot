from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_offline_defaults_are_safe() -> None:
    """默认必须是 mock 模型：没网、没 Key 也能起服务跑测试。"""
    cfg = Settings(_env_file=None)
    assert cfg.llm_provider == "mock"
    assert cfg.agent_max_steps == 12
    assert cfg.agent_max_tool_calls == 8
    assert cfg.is_sqlite is True


def test_real_provider_requires_api_key() -> None:
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, llm_provider="openai_compat", llm_api_key=None)
    assert "LLM_API_KEY" in str(exc_info.value)


def test_real_provider_rejects_bad_base_url() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            llm_provider="openai_compat",
            llm_api_key="test-test",
            llm_base_url="api.deepseek.com/v1",
        )


def test_masked_dump_hides_secret() -> None:
    cfg = Settings(_env_file=None, llm_provider="openai_compat", llm_api_key="test-super-secret")
    dumped = cfg.masked_dump()
    assert dumped["llm_api_key"] == "***"
    assert "test-super-secret" not in str(dumped)


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_MAX_STEPS", "5")
    cfg = Settings(_env_file=None)
    assert cfg.agent_max_steps == 5


def test_provider_alias_is_canonicalized() -> None:
    cfg = Settings(_env_file=None, llm_provider="deepseek", llm_api_key="test-test")
    assert cfg.llm_provider == "openai_compat"
