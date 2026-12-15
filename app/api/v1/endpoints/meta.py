"""运行期元信息：给前端/运维排查用的"这服务现在是什么配置"。

注意这里**不返回** api_key、数据库口令等敏感字段。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.common import MetaResponse

router = APIRouter(tags=["system"])


@router.get("/meta", response_model=MetaResponse, summary="服务配置元信息")
async def meta(request: Request) -> MetaResponse:
    cfg = request.app.state.settings
    return MetaResponse(
        app=cfg.app_name,
        version=cfg.app_version,
        env=cfg.app_env,
        llm_provider=cfg.llm_provider,
        llm_model=cfg.llm_model,
        limits={
            "agent_max_steps": cfg.agent_max_steps,
            "agent_max_tool_calls": cfg.agent_max_tool_calls,
            "agent_task_timeout_s": cfg.agent_task_timeout_s,
            "approval_ttl_minutes": cfg.approval_ttl_minutes,
            "task_concurrency": cfg.task_concurrency,
        },
    )
