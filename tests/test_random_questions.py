from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from rag_service.api import app


def test_random_questions_returns_practice_payload_in_review_mode(monkeypatch):
    sample = AsyncMock(
        return_value=[
            {
                "question_id": "q1",
                "answer": "B",
                "raw_text": "解析",
                "question_text": "题干",
                "image_asset_ids": ["image1"],
            }
        ]
    )
    monkeypatch.setattr(
        app.state, "repo", SimpleNamespace(sample_questions=sample), raising=False
    )
    monkeypatch.setattr(
        app.state,
        "settings",
        SimpleNamespace(local_review=True, request_timeout=1),
        raising=False,
    )
    response = TestClient(app).get("/questions/random?limit=3&review=true")
    assert response.status_code == 200
    assert response.json() == {
        "results": [
            {
                "question_id": "q1",
                "question_text": "题干",
                "image_asset_ids": ["image1"],
                "image_urls": ["/assets/image1?review=true"],
                "exam_category": "gk",
                "category_parent_id": "gk",
                "category_child_id": None,
                "stem_image_asset_ids": ["image1"],
                "stem_image_urls": ["/assets/image1?review=true"],
                "option_items": [],
                "option_image_refs": [],
            }
        ]
    }
    sample.assert_awaited_once_with(3, review=True)


def test_random_questions_rejects_disabled_review_and_invalid_limit(monkeypatch):
    monkeypatch.setattr(
        app.state, "settings", SimpleNamespace(local_review=False), raising=False
    )
    client = TestClient(app)
    assert client.get("/questions/random?review=true").status_code == 403
    assert client.get("/questions/random?limit=0").status_code == 422
    assert client.get("/questions/random?limit=51").status_code == 422
