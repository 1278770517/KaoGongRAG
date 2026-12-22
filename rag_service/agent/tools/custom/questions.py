"""通过共享题库服务提供公开题面搜索与抽题工具。"""

import asyncio
import logging
from typing import Annotated, Literal

from langchain_core.tools import BaseTool, ToolException, tool
from psycopg import Error as PostgresError
from pydantic import Field

from rag_service.categories import CATEGORY_CATALOG, CategoryScope, resolve_scope
from rag_service.retrieval import public_parent, retrieve

logger = logging.getLogger(__name__)

Exam = Literal["gk", "xingce"]
Parent = Annotated[
    str | None, Field(description="题库父类 ID，如 gk、verbal、judgment")
]
Child = Annotated[str | None, Field(description="父类下的子类 ID，如 logical_cloze")]
Limit = Annotated[int, Field(ge=1, le=50, description="最多返回的题目数量")]
_CATALOG = "；".join(
    f"{parent['name']} {parent['id']}"
    + (
        "（"
        + "、".join(f"{child['name']} {child['id']}" for child in parent["children"])
        + "）"
        if parent["children"]
        else ""
    )
    for exam in CATEGORY_CATALOG["exams"]
    for parent in exam["parents"]
)


def _scope(exam, parent, child, *, random=False):
    if random and parent is None and child is None:
        return CategoryScope(exam, None) if exam else None
    if exam is None and parent not in (None, "gk"):
        exam = "xingce"
    try:
        return resolve_scope(exam, parent, child)
    except ValueError as exc:
        logger.warning("question tool rejected scope reason=invalid_category_scope")
        raise ToolException(
            "invalid_category_scope：请检查考试域及父子分类 ID。"
        ) from exc


def _with_images(text, urls):
    links = [f"![题图]({url})" for url in dict.fromkeys(urls)]
    return "\n".join(part for part in (text, *links) if part)


def compact_question(row):
    """只向模型提供作答和讲解所需字段。图形题保留必要的图片链接。"""
    stem = row.get("stem") or row.get("question_text") or ""
    stem_urls = list(row.get("stem_image_urls", []))
    for group in row.get("grouped_option_image_refs", []):
        stem_urls.extend(group.get("image_urls", []))

    options = dict(row.get("options") or {})
    for option in row.get("option_items", []):
        label = option["label"]
        urls = [
            block["url"]
            for block in option["blocks"]
            if block["type"] == "image" and block.get("url")
        ]
        options[label] = _with_images(option.get("text") or options.get(label), urls)

    explanation = row.get("explanation")
    if not explanation:
        # 旧公基记录把解析保存在答案标记后的 OCR 原文中。
        answer_section = (row.get("raw_text") or "").partition("【答案】")[2]
        explanation = (
            answer_section.partition("【解析】")[2].partition("【拓展】")[0].strip()
        )

    return {
        "question_id": row["question_id"],
        "question_text": _with_images(stem, stem_urls),
        "options": options,
        "explanation": _with_images(explanation, row.get("explanation_image_urls", [])),
    }


def create_question_tools(repo, providers, settings) -> tuple[BaseTool, BaseTool]:
    """绑定应用生命周期中的共享依赖，只向模型暴露检索参数。"""

    @tool(
        description=(
            "按已有题目的题干片段或关键词搜索已发布题目。行测须选一个父类，"
            "子类可省略。范围不明确时先向用户确认，空结果不要自动扩大范围。"
            f"分类目录：{_CATALOG}。"
        ),
    )
    async def search_questions(
        query: Annotated[str, Field(min_length=1, max_length=2000)],
        category_parent_id: Parent = None,
        category_child_id: Child = None,
        limit: Limit = 5,
        exam_category: Exam | None = None,
    ) -> dict:
        query = query.strip()
        if not query:
            raise ToolException("搜索内容不能为空。")
        scope = _scope(exam_category, category_parent_id, category_child_id)
        timeout = settings.request_timeout
        logger.info(
            "search_questions started scope=%s limit=%d query_length=%d",
            scope.as_dict(),
            limit,
            len(query),
        )
        try:
            result = await retrieve(
                query,
                repo,
                providers,
                limit=limit,
                review=True,
                scope=scope,
                timeout=timeout,
                deadline=asyncio.get_running_loop().time() + timeout,
                rerank_timeout=settings.rerank_timeout
                if settings.rerank_enabled
                else None,
            )
        except (RuntimeError, TimeoutError, PostgresError) as exc:
            logger.warning("search_questions failed error_type=%s", type(exc).__name__)
            raise ToolException("题库搜索暂时不可用。") from exc
        logger.info(
            "search_questions completed count=%d degraded=%s",
            len(result["results"]),
            result.get("degraded", []),
        )
        return {"results": [compact_question(row) for row in result["results"]]}

    @tool(
        description=(
            "从已发布题库随机抽出指定数量的题目，一次抽样不重复。"
            "用户未指定分类时省略父类和子类，直接随机抽题。"
            "仅指定考试域时在该考试域内抽题，指定子类时同时提供其父类。"
            f"分类目录：{_CATALOG}。"
        ),
    )
    async def random_questions(
        limit: Limit = 5,
        category_parent_id: Parent = None,
        category_child_id: Child = None,
        exam_category: Exam | None = None,
    ) -> dict:
        scope = _scope(
            exam_category, category_parent_id, category_child_id, random=True
        )
        scope_data = scope.as_dict() if scope is not None else None
        logger.info("random_questions started scope=%s limit=%d", scope_data, limit)
        try:
            async with asyncio.timeout(settings.request_timeout):
                rows = await repo.sample_questions(limit, review=True, scope=scope)
        except (TimeoutError, PostgresError) as exc:
            logger.warning("random_questions failed error_type=%s", type(exc).__name__)
            raise ToolException("随机抽题暂时不可用。") from exc
        logger.info("random_questions completed count=%d", len(rows))
        return {
            "results": [
                compact_question(public_parent(row, review=True)) for row in rows
            ],
        }

    search_questions.handle_tool_error = True
    search_questions.handle_validation_error = (
        "请提供 1 到 2000 字符的搜索内容、有效分类及 1 到 50 的数量。"
    )
    random_questions.handle_tool_error = True
    random_questions.handle_validation_error = (
        "请检查分类和数量，数量须在 1 到 50 之间。"
    )
    return search_questions, random_questions
