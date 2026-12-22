import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from rag_service.api import app
from rag_service.config import Settings
from rag_service.providers import Providers
from rag_service.retrieval import retrieve


def test_public_response_hides_raw_answer_and_review_image_link():
    from rag_service.retrieval import public_parent

    parent = {
        "question_id": "q",
        "raw_text": "答案B",
        "images": [{"alt": "答案"}],
        "image_asset_ids": ["a"],
    }
    safe = public_parent(parent)
    assert "raw_text" not in safe and "images" not in safe
    assert public_parent(parent, True)["image_urls"] == ["/assets/a?review=true"]


class RetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_degrades_and_cancellation_propagates(self):
        class Repo:
            async def hydrate(self, *args, **kwargs):
                return {}

        class Providers:
            async def dense(self, *args):
                await asyncio.sleep(60)

            async def sparse(self, *args):
                return []

        result = await retrieve("x", Repo(), Providers(), timeout=0.01)
        self.assertEqual(result["degraded"], ["dense"])
        task = asyncio.create_task(retrieve("x", Repo(), Providers()))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_version_filter_and_single_hydration(self):
        class Repo:
            calls = 0

            async def hydrate(self, ids, review=False):
                self.calls += 1
                return {
                    "q": {
                        "question_id": "q",
                        "question_version": 2,
                        "answer": "secret",
                        "analysis": "secret",
                        "image_asset_ids": [],
                    }
                }

        class Providers:
            async def dense(self, *a):
                return [{"question_id": "q", "question_version": 1}]

            async def sparse(self, *a):
                return [{"question_id": "q", "question_version": 2}]

        repo = Repo()
        result = await retrieve("test", repo, Providers())
        self.assertEqual(repo.calls, 1)
        self.assertEqual(len(result["results"]), 1)
        self.assertNotIn("answer", result["results"][0])

    async def test_degradation(self):
        class Repo:
            async def hydrate(self, *a, **kw):
                return {}

        class Providers:
            async def dense(self, *a):
                raise TimeoutError()

            async def sparse(self, *a):
                return []

        self.assertEqual(
            (await retrieve("x", Repo(), Providers()))["degraded"], ["dense"]
        )


def test_rerank_uses_same_alibaba_workspace_by_default():
    settings = Settings(
        _env_file=None,
        postgres_password="unused",
        embedding_api_key="embedding-key",
        embedding_base_url="https://test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        rerank_enabled=True,
    )
    assert str(settings.rerank_api_url) == (
        "https://test.cn-beijing.maas.aliyuncs.com"
        "/api/v1/services/rerank/text-rerank/text-rerank"
    )
    assert settings.rerank_api_key.get_secret_value() == "embedding-key"


@pytest.mark.parametrize(
    "mode", ["success", "invalid", "http_error", "timeout", "deadline", "single", "off"]
)
def test_search_reranks_visible_current_parents(monkeypatch, mode):
    calls = []

    async def rank(request):
        calls.append(json.loads(request.content))
        assert request.url.path == "/rank"
        assert request.headers["Authorization"] == "Bearer rank-key"
        if mode in {"timeout", "deadline"}:
            await asyncio.sleep(60)
        if mode == "http_error":
            return httpx.Response(429)
        return httpx.Response(
            200,
            json={
                "output": {
                    "results": [
                        {"index": 0, "relevance_score": 0.2},
                        {
                            "index": 0 if mode == "invalid" else 1,
                            "relevance_score": 0.9,
                        },
                    ]
                }
            },
        )

    settings = Settings(
        _env_file=None,
        postgres_password="unused",
        embedding_api_key="embedding-key",
        rerank_enabled=mode != "off",
        rerank_api_url="https://rank.example/rank",
        rerank_api_key="rank-key",
        rerank_timeout=0.05 if mode == "timeout" else 2,
        request_timeout=0.05 if mode == "deadline" else 1,
    )
    parents = {
        key: {
            "question_id": key,
            "question_version": 2,
            "question_text": f"题干 {key}",
            "answer": "答案",
            "raw_text": "解析",
        }
        for key in ("first", "second", "stale")
    }
    hits = [
        {"question_id": key, "question_version": version}
        for key, version in [("first", 2), ("stale", 1), ("hidden", 2), ("second", 2)]
    ]
    monkeypatch.setattr(
        "rag_service.providers.AsyncMilvusClient",
        lambda **_: SimpleNamespace(close=AsyncMock()),
    )
    repo = SimpleNamespace(hydrate=AsyncMock(return_value=parents))
    transport = httpx.MockTransport(rank)

    async def search():
        providers = Providers(settings)
        providers.dense = AsyncMock(return_value=hits[:1] if mode == "single" else hits)
        providers.sparse = AsyncMock(return_value=[])
        if mode != "off":
            await providers.rerank_client.aclose()
        if mode != "off":
            providers.rerank_client = httpx.AsyncClient(transport=transport)
        try:
            monkeypatch.setattr(app.state, "repo", repo, raising=False)
            monkeypatch.setattr(app.state, "settings", settings, raising=False)
            monkeypatch.setattr(app.state, "providers", providers, raising=False)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api:
                return await api.post("/search", json={"query": "相关题目", "limit": 1})
        finally:
            await providers.close()

    response = asyncio.run(search())
    assert response.status_code == 200
    result = response.json()
    (item,) = result["results"]
    assert "answer" not in item and "raw_text" not in item
    if mode == "success":
        assert item["question_id"] == "second"
        assert item["score"] == pytest.approx(1 / 64)
        assert item["rerank_score"] == 0.9
        assert result["degraded"] == []
    else:
        assert item["question_id"] == "first"
        assert "rerank_score" not in item
        assert result["degraded"] == ([] if mode in {"single", "off"} else ["rerank"])
    if mode in {"single", "off"}:
        assert calls == []
    else:
        (payload,) = calls
        assert payload["model"] == "qwen3-rerank"
        assert payload["input"] == {
            "query": "相关题目",
            "documents": ["题干 first", "题干 second"],
        }
