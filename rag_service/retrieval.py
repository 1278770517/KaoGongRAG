"""协调并发召回、父题排名融合和模型重排。"""

import asyncio
import logging

from rag_service.categories import GK_SCOPE, parent_category

logger = logging.getLogger(__name__)


def public_parent(parent, review=False, *, include_review_details=True):
    """普通模式仅返回题干白名单字段；审核模式返回完整父题及可访问的图片 URL。"""
    value = (
        dict(parent)
        if review and include_review_details
        else {
            k: parent[k]
            for k in (
                "question_id",
                "question_version",
                "number",
                "question_text",
                "stem",
                "options",
                "image_asset_ids",
                "source_pages",
            )
            if k in parent
        }
    )

    def image_url(asset):
        return f"/assets/{asset}" + ("?review=true" if review else "")

    private_assets = (
        set()
        if review and include_review_details
        else set(parent.get("explanation_image_asset_ids", []))
    )
    legacy_assets = [
        asset
        for asset in parent.get("image_asset_ids", [])
        if asset not in private_assets
    ]
    stem_assets = [
        asset
        for asset in parent.get("stem_image_asset_ids", legacy_assets)
        if asset not in private_assets
    ]
    if "image_asset_ids" in parent:
        value["image_asset_ids"] = legacy_assets
    value["image_urls"] = [image_url(asset) for asset in legacy_assets]
    value.update(parent_category(parent).as_dict())
    value["stem_image_asset_ids"] = stem_assets
    value["stem_image_urls"] = [image_url(asset) for asset in stem_assets]

    options = parent.get("option_items")
    if options is None:
        options = [
            {
                "option_id": label,
                "label": label,
                "text": text,
                "blocks": [{"type": "text", "text": text}],
            }
            for label, text in parent.get("options", {}).items()
        ]
    value["option_items"] = [
        {
            "option_id": option["option_id"],
            "label": option["label"],
            "text": option["text"],
            "blocks": [
                {"type": "text", "text": block["text"]}
                if block["type"] == "text"
                else {
                    "type": "image",
                    "asset_id": block["asset_id"],
                    "url": image_url(block["asset_id"]),
                }
                for block in option["blocks"]
                if block["type"] == "text"
                or (
                    block["type"] == "image" and block["asset_id"] not in private_assets
                )
            ],
        }
        for option in options
    ]
    value["option_image_refs"] = [
        {
            "option_id": ref["option_id"],
            "image_asset_ids": [
                asset for asset in ref["image_asset_ids"] if asset not in private_assets
            ],
        }
        for ref in parent.get("option_image_refs", [])
    ]
    if "grouped_option_image_refs" in parent:
        value["grouped_option_image_refs"] = []
        for ref in parent["grouped_option_image_refs"]:
            assets = [
                asset for asset in ref["image_asset_ids"] if asset not in private_assets
            ]
            if assets:
                value["grouped_option_image_refs"].append(
                    dict(
                        ref,
                        image_asset_ids=assets,
                        image_urls=[image_url(a) for a in assets],
                    )
                )
    if review and include_review_details:
        value["explanation_image_urls"] = [
            image_url(asset) for asset in parent.get("explanation_image_asset_ids", [])
        ]
    return value


async def _recall(query, repo, providers, limit, review, timeout, scope, index_preview):
    """并发调用 providers 的两路 Milvus 召回，再批量读取 SQL 父题并融合排名。"""

    async def route(name):
        """动态选择 dense/sparse 方法，隔离单路超时；取消异常继续向调用者传播。"""
        try:
            async with asyncio.timeout(timeout):
                # name 为 dense/sparse：实际调用在 providers.py，asyncio 仅负责调度。
                kwargs = (
                    {"scope": scope, "index_preview": index_preview} if scope else {}
                )
                return await getattr(providers, name)(
                    query, limit * 5, review, **kwargs
                )
        except Exception:  # noqa: BLE001 - dependency boundary; cancellation propagates
            return None

    # 两路网络等待可重叠；一条失败仍保留另一条正常结果。
    dense, sparse = await asyncio.gather(route("dense"), route("sparse"))
    degraded = [
        name for name, hits in [("dense", dense), ("sparse", sparse)] if hits is None
    ]
    if len(degraded) == 2:
        raise RuntimeError("All retrieval routes unavailable")
    ids = {h["question_id"] for hits in (dense, sparse) for h in (hits or [])}
    # Milvus 只返回候选标识；SQL 批量补齐父题，并执行状态过滤。
    parents = await repo.hydrate(
        ids, review=review, **({"scope": scope} if scope else {})
    )
    actual_scope = scope or GK_SCOPE
    scores = {}
    for hits in (dense, sparse):
        seen = set()
        for rank, hit in enumerate(hits or [], 1):
            key = hit["question_id"]
            parent = parents.get(key)
            if (
                parent
                and actual_scope.contains(parent)
                and parent["question_version"] == hit["question_version"]
                and key not in seen
            ):
                # 按 chunk 排名计算父题 RRF，每路每题只计一次；60 为平滑常数。
                # 比较排名而非直接相加 COSINE 与 BM25 的不同分值。
                scores[key] = scores.get(key, 0) + 1 / (60 + rank)
                seen.add(key)
    return parents, scores, degraded


async def retrieve(
    query,
    repo,
    providers,
    limit=10,
    review=False,
    timeout=30,
    *,
    deadline=None,
    rerank_timeout=None,
    scope=None,
    index_preview=False,
):
    """重排合规的父题候选，模型失败时直接使用召回融合排名。"""
    async with asyncio.timeout_at(deadline):
        parents, scores, degraded = await _recall(
            query, repo, providers, limit, review, timeout, scope, index_preview
        )

    ranked_ids = sorted(scores, key=scores.__getitem__, reverse=True)
    rerank_scores = {}
    if rerank_timeout is not None:
        candidates = {}
        for key in ranked_ids[: max(30, limit)]:
            text = parents[key].get("question_text")
            if isinstance(text, str) and text.strip():
                candidates[key] = text
        if len(candidates) >= 2:
            now = asyncio.get_running_loop().time()
            rerank_deadline = now + rerank_timeout
            if deadline is not None:
                rerank_deadline = min(rerank_deadline, deadline)
            try:
                if rerank_deadline <= now:
                    raise TimeoutError
                async with asyncio.timeout_at(rerank_deadline):
                    by_index = await providers.rerank(query, list(candidates.values()))
            except (RuntimeError, TimeoutError, ValueError) as exc:
                logger.warning("Question reranking failed (%s)", type(exc).__name__)
                degraded.append("rerank")
            else:
                rerank_scores = {key: by_index[i] for i, key in enumerate(candidates)}
                ranked_ids.sort(
                    key=lambda key: rerank_scores.get(key, -1), reverse=True
                )

    results = []
    for key in ranked_ids[:limit]:
        item = dict(public_parent(parents[key], review), score=scores[key])
        if key in rerank_scores:
            item["rerank_score"] = rerank_scores[key]
        results.append(item)
    response = {
        "results": results,
        "degraded": degraded,
    }
    if scope is not None:
        response["scope"] = scope.as_dict()
    return response
