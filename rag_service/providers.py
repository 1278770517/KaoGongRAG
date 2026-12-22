"""外部服务适配：异步调用百炼与 Milvus，管理向量校验和双路召回。"""

import asyncio
import json
import math

import httpx
from openai import AsyncOpenAI
from pymilvus import AsyncMilvusClient, DataType, Function, FunctionType

from rag_service.categories import GK_SCOPE, parent_category, resolve_scope


class Providers:
    """复用异步客户端，以并发上限约束 embedding 和检索网络请求。"""

    def __init__(self, settings):
        """客户端在当前事件循环创建，整个服务生命周期共享。"""
        self.settings = settings
        self.gate = asyncio.Semaphore(settings.concurrency)
        self.api = AsyncOpenAI(
            api_key=settings.embedding_api_key.get_secret_value(),
            base_url=settings.embedding_base_url,
            timeout=settings.request_timeout,
            max_retries=1,
        )
        self.milvus = AsyncMilvusClient(
            uri=settings.milvus_uri, timeout=settings.request_timeout
        )
        self.collection = settings.milvus_collection
        self._collection_gate = asyncio.Lock()
        self.rerank_client = (
            httpx.AsyncClient(timeout=settings.rerank_timeout)
            if settings.rerank_enabled
            else None
        )

    async def close(self):
        """关闭外部 HTTP 和 Milvus 连接。"""
        if self.rerank_client is not None:
            await self.rerank_client.aclose()
        await self.api.close()
        await self.milvus.close()

    async def rerank(self, query: str, documents: list[str]) -> dict[int, float]:
        """调用百炼原生文本重排接口，按文档索引返回完整的相关性分数。"""
        if self.rerank_client is None:
            raise RuntimeError("Rerank client disabled")
        try:
            async with self.gate:
                response = await self.rerank_client.post(
                    str(self.settings.rerank_api_url),
                    headers={
                        "Authorization": "Bearer "
                        + self.settings.rerank_api_key.get_secret_value()
                    },
                    json={
                        "model": self.settings.rerank_model,
                        "input": {"query": query, "documents": documents},
                        "parameters": {"top_n": len(documents)},
                    },
                )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError("Rerank request failed") from exc

        scores = {}
        try:
            rows = response.json()["output"]["results"]
            for row in rows:
                index = row["index"]
                score = row["relevance_score"]
                if type(index) is not int or index in scores:
                    raise ValueError("Invalid rerank document index")
                if type(score) not in (int, float) or not 0 <= score <= 1:
                    raise ValueError("Invalid rerank score")
                scores[index] = float(score)
        except (KeyError, TypeError) as exc:
            raise ValueError("Invalid rerank response") from exc
        if scores.keys() != set(range(len(documents))):
            raise ValueError("Rerank document mapping mismatch")
        return scores

    async def embed(self, texts):
        """调用百炼并按响应 index 对齐输入，再验证维度、有限值及非零向量。"""
        async with self.gate, asyncio.timeout(self.settings.request_timeout):
            result = await self.api.embeddings.create(
                model=self.settings.embedding_model,
                input=texts,
                dimensions=self.settings.embedding_dim,
                encoding_format="float",
            )
        rows = sorted(result.data, key=lambda r: r.index)
        if [r.index for r in rows] != list(range(len(texts))):
            raise ValueError("Embedding mapping mismatch")
        vectors = [r.embedding for r in rows]
        if any(
            len(v) != self.settings.embedding_dim
            or not any(v)
            or not all(math.isfinite(x) for x in v)
            for v in vectors
        ):
            raise ValueError("Invalid embedding")
        return vectors

    async def initialize(self, *, collection=None, classified=False):
        """集合不存在时创建 BM25/dense schema；已有集合继续使用，不为每份 PDF 建集合。"""
        collection = collection or self.collection
        async with self._collection_gate:
            if not await self.milvus.has_collection(collection):
                await self._create_collection(collection, classified)

    async def _create_collection(self, collection, classified):
        schema = self.milvus.create_schema(auto_id=False, enable_dynamic_field=False)
        text_fields = [
            ("chunk_id", 256),
            ("question_id", 256),
            ("status", 64),
            ("retrieval_text", 16000),
        ]
        if classified:
            text_fields.extend(
                (field, 64)
                for field in (*GK_SCOPE.as_dict(), "view_type", "material_id")
            )
        for field, size in text_fields:
            opts = (
                {"enable_analyzer": True, "analyzer_params": {"type": "chinese"}}
                if field == "retrieval_text"
                else {}
            )
            schema.add_field(
                field,
                DataType.VARCHAR,
                max_length=size,
                is_primary=field == "chunk_id",
                **opts,
            )
        schema.add_field("question_version", DataType.INT64)
        schema.add_field("image_asset_ids", DataType.JSON)
        if classified:
            for field in (
                "stem_image_asset_ids",
                "option_image_refs",
                "explanation_image_asset_ids",
            ):
                schema.add_field(field, DataType.JSON)
        schema.add_field(
            "dense_vector", DataType.FLOAT_VECTOR, dim=self.settings.embedding_dim
        )
        schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_function(
            Function(
                name="bm25",
                input_field_names=["retrieval_text"],
                output_field_names=["sparse_vector"],
                function_type=FunctionType.BM25,
            )
        )
        indexes = self.milvus.prepare_index_params()
        indexes.add_index(
            field_name="dense_vector", index_type="AUTOINDEX", metric_type="COSINE"
        )
        indexes.add_index(
            field_name="sparse_vector",
            index_type="SPARSE_INVERTED_INDEX",
            metric_type="BM25",
        )
        await self.milvus.create_collection(
            collection,
            schema=schema,
            index_params=indexes,
            consistency_level="Strong",
        )

    async def search(self, data, field, limit, review, *, collection=None, scope=None):
        """向 Milvus 执行指定向量字段查询，普通模式只召回 published 记录。"""
        filters = [] if review else ['status == "published"']
        if scope is not None:
            filters.extend(
                f"{key} == {json.dumps(value)}"
                for key, value in scope.as_dict().items()
                if value is not None
            )
            if not review:
                filters.append('view_type == "question"')
        async with self.gate, asyncio.timeout(self.settings.request_timeout):
            result = await self.milvus.search(
                collection or self.collection,
                data=[data],
                anns_field=field,
                filter=" and ".join(filters),
                limit=limit,
                output_fields=["question_id", "question_version"],
                search_params={
                    "metric_type": "BM25" if field == "sparse_vector" else "COSINE"
                },
                consistency_level="Strong",
            )
        return [hit["entity"] for hit in result[0]]

    def _search_target(self, scope, index_preview):
        if index_preview:
            return self.settings.milvus_gk_shadow_collection, GK_SCOPE
        if scope is not None and scope.exam_category == "xingce":
            return self.settings.milvus_xingce_collection, scope
        return self.collection, None

    async def dense(self, query, limit, review, *, scope=None, index_preview=False):
        """先生成查询向量，再调用 Milvus COSINE 检索。"""
        collection, filter_scope = self._search_target(scope, index_preview)
        return await self.search(
            (await self.embed([query]))[0],
            "dense_vector",
            limit,
            review,
            collection=collection,
            scope=filter_scope,
        )

    async def sparse(self, query, limit, review, *, scope=None, index_preview=False):
        """直接把查询文本交给 Milvus 的内建 BM25。"""
        collection, filter_scope = self._search_target(scope, index_preview)
        return await self.search(
            query,
            "sparse_vector",
            limit,
            review,
            collection=collection,
            scope=filter_scope,
        )

    async def index(self, chunks, *, collection=None, classified=False):
        """Route each exam to its configured collection or write an explicit backfill."""
        if collection is not None:
            await self._index(chunks, collection, classified)
            return
        by_exam = {"gk": [], "xingce": []}
        for chunk in chunks:
            category = parent_category(chunk)
            resolve_scope(
                category.exam_category,
                category.category_parent_id,
                category.category_child_id,
            )
            by_exam[category.exam_category].append(chunk)
        if by_exam["gk"]:
            await self._index(by_exam["gk"], self.collection, classified=False)
        if by_exam["xingce"]:
            target = self.settings.milvus_xingce_collection
            await self.initialize(collection=target, classified=True)
            await self._index(by_exam["xingce"], target, classified=True)

    async def _index(self, chunks, collection, classified):
        """按批生成向量并 upsert；写入后验证主键集合与抽样稀疏召回。"""
        # 同 chunk_id 更新，新增 ID 追加；这不是语义相似去重，也不自动删除旧块。
        fields = (
            "chunk_id",
            "question_id",
            "status",
            "retrieval_text",
            "question_version",
            "image_asset_ids",
        )
        for start in range(0, len(chunks), 10):
            batch = chunks[start : start + 10]
            vectors = await self.embed([c["retrieval_text"] for c in batch])
            rows = [
                dict({key: c[key] for key in fields}, dense_vector=v)
                for c, v in zip(batch, vectors, strict=True)
            ]
            if classified:
                for row, chunk in zip(rows, batch, strict=True):
                    category = parent_category(chunk)
                    row.update(
                        exam_category=category.exam_category,
                        category_parent_id=category.category_parent_id,
                        category_child_id=category.category_child_id or "",
                        view_type=chunk["view_type"],
                        material_id=chunk.get("material_id") or "",
                        stem_image_asset_ids=chunk.get("stem_image_asset_ids", []),
                        option_image_refs=chunk.get("option_image_refs", []),
                        explanation_image_asset_ids=chunk.get(
                            "explanation_image_asset_ids", []
                        ),
                    )
            await self.milvus.upsert(collection, rows)
        if chunks:
            await self.milvus.flush(collection)
        for start in range(0, len(chunks), 100):
            ids = [c["chunk_id"] for c in chunks[start : start + 100]]
            found = await self.milvus.query(
                collection,
                filter="chunk_id in " + json.dumps(ids),
                output_fields=["chunk_id"],
                consistency_level="Strong",
            )
            if {r["chunk_id"] for r in found} != set(ids):
                raise RuntimeError("Index verification failed")
        if chunks:
            hits = await self.search(
                chunks[0]["retrieval_text"],
                "sparse_vector",
                100,
                True,
                collection=collection,
                scope=parent_category(chunks[0]) if classified else None,
            )
            if not any(h["question_id"] == chunks[0]["question_id"] for h in hits):
                raise RuntimeError("Index search verification failed")
