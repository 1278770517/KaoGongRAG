"""Copy the currently indexed public-basics corpus into a preview collection."""

import asyncio
import json

from psycopg_pool import AsyncConnectionPool

from .config import Settings
from .providers import Providers


async def legacy_chunks(pool):
    """Read the active parent version and corresponding chunks from the same snapshot."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            """
            SELECT q.question_id, q.question_version, q.status, j.chunks
              FROM rag_questions q LEFT JOIN rag_jobs j ON j.job_id = q.index_job
             WHERE q.indexed AND COALESCE(q.payload->>'exam_category', 'gk') IN ('gk', '公基常识')
             ORDER BY q.question_id
            """
        )
        rows = await cursor.fetchall()

    chunks = []
    for question_id, version, status, stored in rows:
        matching = [
            chunk
            for chunk in stored or []
            if chunk["question_id"] == question_id
            and chunk["question_version"] == version
        ]
        if not matching:
            raise ValueError(
                f"No active chunks for {question_id}; preview was not written"
            )
        for chunk in matching:
            chunks.append(
                dict(
                    chunk,
                    status=status,
                    exam_category="gk",
                    category_parent_id="gk",
                    category_child_id=None,
                    stem_image_asset_ids=[],
                    option_image_refs=[],
                    explanation_image_asset_ids=[],
                )
            )
    return len(rows), chunks


async def backfill():
    settings = Settings()
    async with AsyncConnectionPool(
        settings.conninfo, open=False, min_size=1, max_size=1
    ) as pool:
        count, chunks = await legacy_chunks(pool)
    if not chunks:
        raise ValueError("No indexed public-basics questions to backfill")

    providers = Providers(settings)
    try:
        await providers.initialize(
            collection=settings.milvus_gk_shadow_collection, classified=True
        )
        await providers.index(
            chunks, collection=settings.milvus_gk_shadow_collection, classified=True
        )
    finally:
        await providers.close()
    print(
        json.dumps(
            {
                "collection": settings.milvus_gk_shadow_collection,
                "parents": count,
                "chunks": len(chunks),
            }
        )
    )


if __name__ == "__main__":
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(backfill())
