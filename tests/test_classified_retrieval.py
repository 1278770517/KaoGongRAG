import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from rag_service.api import app
from rag_service.categories import resolve_scope
from rag_service.config import Settings
from rag_service.providers import Providers


def test_category_scope_applies_to_both_routes_and_hydration(monkeypatch):
    calls = []
    figure = {
        "question_id": "figure",
        "question_version": 1,
        "exam_category": "xingce",
        "category_parent_id": "judgment",
        "category_child_id": "figure_reasoning",
        "question_text": "选出符合规律的选项",
        "options": {"A": ""},
        "answer": "A",
        "image_asset_ids": ["stem", "choice", "explanation"],
        "stem_image_asset_ids": ["stem"],
        "explanation_image_asset_ids": ["explanation"],
        "option_items": [
            {
                "option_id": "A",
                "label": "A",
                "text": "",
                "blocks": [{"type": "image", "asset_id": "choice"}],
            }
        ],
        "option_image_refs": [{"option_id": "A", "image_asset_ids": ["choice"]}],
    }
    analogy = dict(figure, question_id="analogy", category_child_id="analogy_reasoning")
    hydrate = AsyncMock(return_value={"figure": figure, "analogy": analogy})
    sample = AsyncMock(return_value=[figure])
    settings = Settings(
        _env_file=None, postgres_password="test", embedding_api_key="test"
    )

    async def milvus_search(collection, **kwargs):
        calls.append((collection, kwargs["anns_field"], kwargs["filter"]))
        if kwargs["anns_field"] == "dense_vector":
            raise RuntimeError("temporarily unavailable")
        # Simulate a stale category in Milvus returning a current SQL row.
        return [
            [
                {"entity": {"question_id": id_, "question_version": 1}}
                for id_ in ("figure", "analogy")
            ]
        ]

    monkeypatch.setattr(
        "rag_service.providers.AsyncMilvusClient",
        lambda **_: SimpleNamespace(search=milvus_search, close=AsyncMock()),
    )
    # The test never sends an external embedding request.
    monkeypatch.setattr(Providers, "embed", AsyncMock(return_value=[[1.0]]))
    providers = Providers(settings)
    monkeypatch.setattr(app.state, "settings", settings, raising=False)
    monkeypatch.setattr(app.state, "providers", providers, raising=False)
    monkeypatch.setattr(
        app.state,
        "repo",
        SimpleNamespace(hydrate=hydrate, sample_questions=sample),
        raising=False,
    )
    scope = resolve_scope("xingce", "judgment", "figure_reasoning")
    client = TestClient(app)
    try:
        catalog = client.get("/categories").json()
        judgment = catalog["exams"][1]["parents"][0]
        assert judgment["id"] == "judgment"
        assert "figure_reasoning" in {child["id"] for child in judgment["children"]}

        response = client.post("/search", json={"query": "图形", **scope.as_dict()})
        assert response.status_code == 200
        result = response.json()
        assert result["scope"] == scope.as_dict()
        assert result["degraded"] == ["dense"]
        (item,) = result["results"]
        assert item["question_id"] == "figure"
        assert item["image_asset_ids"] == ["stem", "choice"]
        assert item["stem_image_urls"] == ["/assets/stem"]
        assert item["option_items"][0]["blocks"] == [
            {"type": "image", "asset_id": "choice", "url": "/assets/choice"}
        ]
        assert "explanation_image_asset_ids" not in item
        assert "answer" not in item
        hydrate.assert_awaited_once_with(
            {"figure", "analogy"}, review=False, scope=scope
        )
        assert {field for _, field, _ in calls} == {"dense_vector", "sparse_vector"}
        assert {collection for collection, _, _ in calls} == {
            settings.milvus_xingce_collection
        }
        assert {predicate for _, _, predicate in calls} == {
            (
                'status == "published" and exam_category == "xingce" '
                'and category_parent_id == "judgment" and category_child_id == "figure_reasoning" '
                'and view_type == "question"'
            )
        }

        response = client.get("/questions/random", params=scope.as_dict())
        assert response.status_code == 200
        assert response.json()["scope"] == scope.as_dict()
        sample.assert_awaited_once_with(10, review=False, scope=scope)

        response = client.post(
            "/search",
            json={"query": "图形", **scope.as_dict(), "category_parent_id": "verbal"},
        )
        assert response.status_code == 422
        assert response.json() == {"detail": "invalid_category_scope"}
    finally:
        asyncio.run(providers.close())


def test_default_and_preview_use_different_collections(monkeypatch):
    settings = Settings(
        _env_file=None, postgres_password="test", embedding_api_key="test"
    )
    monkeypatch.setattr(
        "rag_service.providers.AsyncMilvusClient", lambda **_: SimpleNamespace()
    )
    providers = Providers(settings)
    scope = resolve_scope()
    assert providers._search_target(scope, False) == (settings.milvus_collection, None)
    assert providers._search_target(scope, True) == (
        settings.milvus_gk_shadow_collection,
        scope,
    )
    asyncio.run(providers.api.close())
