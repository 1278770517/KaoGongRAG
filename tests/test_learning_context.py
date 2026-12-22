import pytest
from deepagents import create_deep_agent
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.store.memory import InMemoryStore

from rag_service.agent import middleware


async def capture(request):
    return request


@pytest.mark.asyncio
async def test_compaction_keeps_recent_question_and_its_tool_call():
    policy = middleware.LearningContextMiddleware(InMemoryStore(), "learner", max_context_chars=700)
    recent = [
        HumanMessage(content="查一道逻辑填空"),
        AIMessage(content="", tool_calls=[{"name": "search_questions", "args": {}, "id": "c1"}]),
        ToolMessage(content="有关语言交流的题面", tool_call_id="c1"),
        AIMessage(content="查到了"),
        HumanMessage(content="讲讲刚才那题"),
    ]
    history = [HumanMessage(content="旧问题" * 1000), AIMessage(content="旧回答"), *recent]
    sent = await policy.awrap_model_call(ModelRequest(model=None, messages=history), capture)
    assert sent.messages == recent
    assert len(history) == 7


@pytest.mark.asyncio
async def test_profile_updates_are_user_scoped_and_legacy_preference_is_injected():
    store = InMemoryStore()
    await store.aput(("smoke_agent", "learner", "learning"), "preference", {"text": "用生活例子"})
    policy = middleware.LearningContextMiddleware(store, "learner")
    await policy.update_profile("weak_type", "逻辑填空", "容易忽略转折词")
    await policy.update_profile("weak_type", "逻辑填空", "现在主要卡在近义词辨析")
    request = ModelRequest(model=None, system_prompt="你是练习助手", messages=[])
    sent = await middleware.LearningContextMiddleware(store, "learner").awrap_model_call(request, capture)
    assert "你是练习助手" in sent.system_message.text
    assert "用生活例子" in sent.system_message.text
    assert "近义词辨析" in sent.system_message.text
    assert "忽略转折词" not in sent.system_message.text
    other = await middleware.LearningContextMiddleware(store, "other").awrap_model_call(request, capture)
    assert other.system_message == request.system_message


@pytest.mark.asyncio
async def test_current_turn_trims_oversized_tool_body_but_keeps_call_id():
    policy = middleware.LearningContextMiddleware(InMemoryStore(), "learner", max_context_chars=700)
    original = ToolMessage(content="题干和长解析" * 2000, tool_call_id="c1")
    messages = [
        HumanMessage(content="查题"),
        AIMessage(content="", tool_calls=[{"name": "search_questions", "args": {}, "id": "c1"}]),
        original,
    ]
    sent = await policy.awrap_model_call(ModelRequest(model=None, messages=messages), capture)
    assert sent.messages[:2] == messages[:2]
    assert sent.messages[-1].tool_call_id == "c1"
    assert len(sent.messages[-1].content) < 700
    assert len(original.content) > 700


class ProfileModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.asyncio
@pytest.mark.parametrize("user_text, saved", [("我总看漏转折词", True), ("请讲一下这道题", False)])
async def test_agent_profile_tool_requires_evidence_in_user_message(user_text, saved):
    store = InMemoryStore()
    policy = middleware.LearningContextMiddleware(store, "learner")
    model = ProfileModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "update_learning_profile",
            "args": {"kind": "solving_gap", "topic": "转折词", "note": "容易看漏", "evidence": "我总看漏转折词"},
            "id": "update-1",
        }]),
        AIMessage(content="这轮结束"),
    ])
    agent = create_deep_agent(model=model, store=store, middleware=[policy])
    await agent.ainvoke({"messages": [HumanMessage(content=user_text)]})
    sent = await policy.awrap_model_call(ModelRequest(model=None, messages=[]), capture)
    if saved:
        assert "容易看漏" in sent.system_message.text
    else:
        assert sent.system_message is None
