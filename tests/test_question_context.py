import json
from unittest.mock import AsyncMock, Mock

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import HumanMessage, ToolMessage

from rag_service.agent.middleware import QuestionContextMiddleware


@pytest.mark.asyncio
async def test_compacts_old_question_results_without_mutating_history():
    old = ToolMessage(
        name="search_questions",
        tool_call_id="search-1",
        content=json.dumps(
            {
                "results": [
                    {
                        "question_id": "q1",
                        "stem": "题干",
                        "options": {"A": "选项"},
                        "explanation": "解析",
                        "answer_source": {"text": "s" * 10000},
                    }
                ],
                "scope": {"exam_category": "xingce"},
            }
        ),
    )
    current = ToolMessage(
        name="random_questions",
        tool_call_id="random-1",
        content='{"results":[{"question_id":"q2","question_text":"题干","options":{},"explanation":""}]}',
    )
    web = ToolMessage(name="web_search", tool_call_id="web-1", content="search page")
    request = ModelRequest(
        model=Mock(), messages=[old, current, web, HumanMessage(content="讲第一题")]
    )
    handler = AsyncMock()
    await QuestionContextMiddleware().awrap_model_call(request, handler)
    outgoing = handler.call_args.args[0].messages
    assert json.loads(outgoing[0].content) == {
        "results": [
            {
                "question_id": "q1",
                "question_text": "题干",
                "options": {"A": "选项"},
                "explanation": "解析",
            }
        ]
    }
    assert outgoing[0].tool_call_id == old.tool_call_id
    assert outgoing[1:] == request.messages[1:]
    assert "answer_source" in old.content
