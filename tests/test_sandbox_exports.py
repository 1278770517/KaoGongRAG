import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from rag_service.agent import middleware
from rag_service.agent.tools import custom


@pytest.mark.asyncio
async def test_download_saves_markdown_outside_sandbox(tmp_path):
    body = "# 错题合集\n".encode()
    proxy = SimpleNamespace(aexecute=AsyncMock(return_value=SimpleNamespace(
        exit_code=0, output=base64.b64encode(body).decode(),
    )))
    tool = custom.create_download_markdown_tool(proxy, tmp_path)

    result = await tool.ainvoke({"filename": "错题合集.md"})

    assert result["ok"] is True
    assert result["filename"] == "错题合集.md"
    assert (tmp_path / result["artifact_id"] / result["filename"]).read_bytes() == body
    assert "# 错题合集" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["../题目.md", "题目.exe", "C:\\题目.md"])
async def test_download_rejects_invalid_names_before_accessing_sandbox(tmp_path, filename):
    proxy = SimpleNamespace(aexecute=AsyncMock())
    tool = custom.create_download_markdown_tool(proxy, tmp_path)

    result = await tool.ainvoke({"filename": filename})

    assert result["ok"] is False
    proxy.aexecute.assert_not_awaited()


@pytest.mark.asyncio
async def test_workspace_is_created_and_added_to_model_instructions():
    from langchain.agents.middleware import ModelRequest

    proxy = SimpleNamespace(aexecute=AsyncMock(return_value=SimpleNamespace(exit_code=0)))
    policy = middleware.SandboxWorkspaceMiddleware(proxy)
    await policy.abefore_agent({}, None)
    handler = AsyncMock()
    await policy.awrap_model_call(ModelRequest(model=None, messages=[], system_prompt="行测助手"), handler)

    assert "/workspace/exports" in proxy.aexecute.await_args.args[0]
    prompt = handler.await_args.args[0].system_message.text
    assert "行测助手" in prompt
    assert "/workspace/exports" in prompt
    assert "download_markdown" in prompt
