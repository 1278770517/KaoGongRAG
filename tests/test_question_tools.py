from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from rag_service.agent.tools.custom import create_question_tools, questions
from rag_service.categories import resolve_scope


@pytest.mark.asyncio
async def test_search_passes_validated_scope_and_returns_compact_questions(monkeypatch):
    backend_result = {
        "results": [
            {
                "question_id": "q1",
                "stem": "题干",
                "question_text": "重复题干",
                "options": {"A": "选项"},
                "stem_image_urls": ["/assets/stem?review=true"],
                "option_items": [
                    {
                        "label": "A",
                        "text": "选项",
                        "blocks": [
                            {"type": "image", "url": "/assets/option?review=true"}
                        ],
                    }
                ],
                "explanation": "解析",
                "answer_source": {"text": "private-source"},
                "raw_text": "原文",
                "pair_id": "pair",
                "score": 0.5,
            }
        ],
        "degraded": ["dense"],
        "scope": {"exam_category": "xingce"},
    }
    retrieve = AsyncMock(return_value=backend_result)
    monkeypatch.setattr(questions, "retrieve", retrieve)
    settings = SimpleNamespace(
        request_timeout=1, rerank_enabled=True, rerank_timeout=0.2
    )
    search, _ = create_question_tools(object(), object(), settings)
    result = await search.ainvoke(
        {
            "query": "  段落  ",
            "category_parent_id": "verbal",
            "category_child_id": "logical_cloze",
        }
    )
    assert result == {
        "results": [
            {
                "question_id": "q1",
                "question_text": "题干\n![题图](/assets/stem?review=true)",
                "options": {"A": "选项\n![题图](/assets/option?review=true)"},
                "explanation": "解析",
            }
        ]
    }
    assert retrieve.call_args.args[0] == "段落"
    assert retrieve.call_args.kwargs["scope"] == resolve_scope(
        "xingce", "verbal", "logical_cloze"
    )
    assert retrieve.call_args.kwargs["review"] is True
    assert retrieve.call_args.kwargs["rerank_timeout"] == 0.2
    assert "invalid_category_scope" in await search.ainvoke(
        {
            "query": "段落",
            "category_parent_id": "verbal",
            "category_child_id": "figure_reasoning",
        }
    )
    retrieve.assert_awaited_once()


@pytest.mark.asyncio
async def test_random_uses_all_categories_when_no_filters_and_hides_answers():
    repo = SimpleNamespace(
        sample_questions=AsyncMock(
            return_value=[
                {
                    "question_id": "q1",
                    "exam_category": "xingce",
                    "category_parent_id": "judgment",
                    "category_child_id": "figure_reasoning",
                    "answer": "A",
                    "question_text": "旧题干",
                    "options": {"A": "旧选项"},
                    "raw_text": "旧题干【答案】A【解析】旧解析【拓展】其他资料",
                    "question_source": {"text": "private-source"},
                }
            ]
        )
    )
    _, random = create_question_tools(
        repo, object(), SimpleNamespace(request_timeout=1)
    )
    result = await random.ainvoke({"limit": 3})
    repo.sample_questions.assert_awaited_once_with(3, review=True, scope=None)
    assert result == {
        "results": [
            {
                "question_id": "q1",
                "question_text": "旧题干",
                "options": {"A": "旧选项"},
                "explanation": "旧解析",
            }
        ]
    }

    await random.ainvoke(
        {
            "limit": 2,
            "category_parent_id": "judgment",
            "category_child_id": "figure_reasoning",
        }
    )
    repo.sample_questions.assert_awaited_with(
        2, review=True, scope=resolve_scope("xingce", "judgment", "figure_reasoning")
    )
