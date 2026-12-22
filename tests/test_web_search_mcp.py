from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_web_search_calls_bailian_mcp(monkeypatch):
    from rag_service.agent.tools.mcp import web_search, websearch

    session = AsyncMock()
    session.call_tool.return_value = SimpleNamespace(
        isError=False, structuredContent={"results": [{"url": "https://example.com"}]}
    )
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")

    @asynccontextmanager
    async def connect(url, **kwargs):
        assert url == "https://dashscope.aliyuncs.com/api/v1/mcps/WebSearch/mcp"
        assert kwargs["headers"] == {"Authorization": "Bearer test-key"}
        yield None, None, None

    @asynccontextmanager
    async def session_context(*args):
        yield session

    monkeypatch.setattr(websearch, "streamablehttp_client", connect)
    monkeypatch.setattr(websearch, "ClientSession", session_context)
    result = await web_search.ainvoke({"query": "  公考常识  "})
    assert result == {"results": [{"url": "https://example.com"}]}
    session.initialize.assert_awaited_once()
    session.call_tool.assert_awaited_once_with(
        "bailian_web_search", {"query": "公考常识"}
    )
    session.call_tool.return_value.isError = True
    assert await web_search.ainvoke({"query": "公考"}) == "百炼网页搜索调用失败。"
