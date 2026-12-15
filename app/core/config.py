"""配置中心：所有可变参数只在这里定义一次。

两条原则：
1. **敏感信息只从环境变量读**，且用 `SecretStr` 包装，`model_dump()` 不会泄漏；
2. **启动期 fail-fast**：配置非法（比如选了真实模型却没给 Key）直接抛错，
   而不是等到第一次调用模型才 401。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]  # app/core/config.py -> 项目根目录
DATA_DIR = BASE_DIR / "data"


def _sqlite_url(path: Path) -> str:
    # 统一正斜杠：Windows 反斜杠在 URL 里会被当成转义
    return f"sqlite+aiosqlite:///{path.as_posix()}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- 应用 ----
    app_name: str = "OpsPilot"
    app_version: str = "0.1.0"
    app_env: Literal["dev", "test", "prod"] = "dev"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    # mock = 预置数据；live = 真实 HTTP/日志/进程（demo_shop）
    backend: Literal["mock", "live"] = "mock"

    # ---- 存储 ----
    database_url: str = Field(default_factory=lambda: _sqlite_url(DATA_DIR / "app.sqlite"))
    checkpoint_db_url: str = Field(default_factory=lambda: str(DATA_DIR / "checkpoints.sqlite"))

    # ---- 大模型 ----
    # 允许常见别名：deepseek / qwen / openai / vllm 仍然走 OpenAI 兼容协议，
    # 这样用户填 `LLM_PROVIDER=deepseek` 不会因为枚举值而启动失败
    llm_provider: Literal[
        "mock", "openai_compat", "deepseek", "qwen", "openai", "vllm"
    ] = "mock"
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: SecretStr | None = None
    llm_model: str = "deepseek-chat"
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 2

    # ---- Agent 预算（P4 生效，这里先定义好，避免后面改动配置契约）----
    agent_max_steps: int = 12
    agent_max_tool_calls: int = 8
    agent_task_timeout_s: float = 180.0
    approval_ttl_minutes: int = 30
    task_concurrency: int = 2

    # ---- 日志 ----
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"
    log_llm_prompt: bool = False

    @field_validator("llm_provider")
    @classmethod
    def _canonical_provider(cls, value: str) -> str:
        return "mock" if value == "mock" else "openai_compat"

    @model_validator(mode="after")
    def _validate_llm(self) -> Settings:
        if self.llm_provider == "openai_compat":
            key = self.llm_api_key.get_secret_value() if self.llm_api_key else ""
            if not key.strip():
                raise ValueError(
                    "LLM_API_KEY 未配置。使用真实模型时请在 .env 中设置 "
                    "LLM_API_KEY；离线开发/测试请设 LLM_PROVIDER=mock。"
                )
            if not self.llm_base_url.startswith(("http://", "https://")):
                raise ValueError("LLM_BASE_URL 必须以 http:// 或 https:// 开头")
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    def masked_dump(self) -> dict[str, object]:
        """给 `cli doctor` 用的安全视图：密钥只显示是否已配置。"""
        data = self.model_dump()
        data["llm_api_key"] = "***" if self.llm_api_key else None
        return data


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings() -> None:
    """测试用：清掉缓存后重新读环境变量。"""
    get_settings.cache_clear()
