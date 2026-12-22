"""通过百炼的 Streamable HTTP MCP 调用网页搜索。"""

import asyncio
import logging
import os
from pathlib import Path
from time import monotonic
from typing import Annotated

from dotenv import dotenv_values
from langchain_core.tools import StructuredTool, ToolException
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from pydantic import Field

WEB_SEARCH_URL = "https://dashscope.aliyuncs.com/api/v1/mcps/WebSearch/mcp"
BAILIAN_TOOL_NAME = "bailian_web_search"
ENV_FILE = Path(__file__).resolve().parents[4] / ".env"
logger = logging.getLogger(__name__)


async def _search(
    query: Annotated[str, Field(min_length=1, max_length=2000)],
) -> dict | str:
    """搜索公开网页，返回可用于引用的资料。查询只包含公开主题和关键词。"""
    query = query.strip()
    if not query:
        raise ToolException("搜索词不能为空。")

    env = dotenv_values(ENV_FILE)
    key = (
        os.getenv("DASHSCOPE_API_KEY")
        or env.get("DASHSCOPE_API_KEY")
        or os.getenv("OCR_API_KEY")
        or env.get("OCR_API_KEY")
        or ""
    ).strip()
    if not key:
        logger.warning("web search skipped reason=missing_credentials")
        raise ToolException("网页搜索需要配置 DASHSCOPE_API_KEY。")

    started = monotonic()
    logger.info("web search started tool=%s", BAILIAN_TOOL_NAME)
    try:
        async with asyncio.timeout(20):
            async with (
                streamablehttp_client(
                    WEB_SEARCH_URL, headers={"Authorization": f"Bearer {key}"}
                ) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await session.call_tool(BAILIAN_TOOL_NAME, {"query": query})
    except TimeoutError as exc:
        logger.warning("web search failed reason=timeout")
        raise ToolException("百炼网页搜索超时。") from exc
    except Exception as exc:
        logger.warning("web search failed error_type=%s", type(exc).__name__)
        raise ToolException("无法连接百炼网页搜索，请检查服务开通和密钥。") from exc

    if result.isError:
        logger.warning("web search failed reason=remote_tool_error")
        raise ToolException("百炼网页搜索调用失败。")
    logger.info("web search completed duration_ms=%.0f", (monotonic() - started) * 1000)
    if result.structuredContent is not None:
        return result.structuredContent
    return "\n".join(block.text for block in result.content if block.type == "text")


web_search = StructuredTool.from_function(
    coroutine=_search,
    name="web_search",
    handle_tool_error=True,
    handle_validation_error="请输入 1 到 2000 个字符的搜索词。",
)
