"""工具清单：把 function schema 暴露出来，方便前端渲染与调试。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.schemas.agent import ToolInfo, ToolsResponse

router = APIRouter(tags=["tools"])


@router.get("/tools", response_model=ToolsResponse, summary="列出所有工具及参数 schema")
async def list_tools(request: Request) -> ToolsResponse:
    registry = request.app.state.runner.registry
    return ToolsResponse(items=[ToolInfo(**item) for item in registry.describe()])
