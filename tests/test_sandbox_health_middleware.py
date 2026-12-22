from unittest.mock import Mock

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from opensandbox.exceptions.sandbox import SandboxApiException

from rag_service.agent.middleware import SandboxHealthMiddleware
from rag_service.agent.sandbox import OpenSandboxBackend, SandboxBackendProxy
from rag_service.agent.sandbox.open_sandbox_backend import SandboxHealthError


@pytest.mark.parametrize("status", [404, 503, None])
def test_before_agent_health_gate_precedes_model(status):
    backend = object.__new__(OpenSandboxBackend)
    backend._sandbox = Mock(id="test")
    backend._sandbox.is_healthy.return_value = status is None
    backend._sandbox.get_info.side_effect = SandboxApiException(status_code=status)
    model = FakeListChatModel(responses=["first", "second"])
    agent = create_agent(
        model=model, middleware=[SandboxHealthMiddleware(SandboxBackendProxy(backend))]
    )
    request = {"messages": [{"role": "user", "content": "hello"}]}

    if status is None:
        assert agent.invoke(request)["messages"][-1].content == "first"
        backend._sandbox.get_info.assert_not_called()
    else:
        with pytest.raises(SandboxHealthError) as error:
            agent.invoke(request)
        assert error.value.code == (
            "sandbox_expired" if status == 404 else "sandbox_unavailable"
        )
        assert model.i == 0
    backend._sandbox.is_healthy.assert_called_once()


@pytest.mark.asyncio
async def test_async_before_agent_allows_text_only_invocation():
    agent = create_agent(
        model=FakeListChatModel(responses=["text reply"]),
        middleware=[SandboxHealthMiddleware(None)],
    )
    result = await agent.ainvoke({"messages": [{"role": "user", "content": "hello"}]})
    assert result["messages"][-1].content == "text reply"
