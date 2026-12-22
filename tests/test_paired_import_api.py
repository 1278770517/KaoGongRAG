from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from rag_service import paired_api
from rag_service.api import app
from rag_service.categories import resolve_scope


@pytest.mark.asyncio
async def test_paired_import_indexes_only_claimed_job(monkeypatch, tmp_path):
    parents = [{"question_id": "question"}]
    chunks = [{"chunk_id": "chunk", "exam_category": "xingce"}]
    prepared = (parents, chunks, [], [])
    repo = SimpleNamespace(
        stage=AsyncMock(return_value="job"),
        claim=AsyncMock(return_value={"chunks": chunks, "claim_token": "lease"}),
        finish=AsyncMock(),
        job_status=AsyncMock(return_value={"job_id": "job", "status": "completed"}),
    )
    providers = SimpleNamespace(index=AsyncMock())
    monkeypatch.setattr(app.state, "repo", repo, raising=False)
    monkeypatch.setattr(app.state, "providers", providers, raising=False)
    monkeypatch.setattr(
        app.state, "settings", SimpleNamespace(asset_root=tmp_path), raising=False
    )

    def prepare(*args):
        assert args[-1] == resolve_scope("xingce", "verbal", "logical_cloze")
        return prepared

    monkeypatch.setattr(paired_api, "prepare_upload", prepare)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/imports/paired",
            files={
                "question_file": ("questions.pdf", b"%PDF-questions"),
                "answer_file": ("answers.pdf", b"%PDF-answers"),
            },
            data={"category_parent_id": "verbal", "category_child_id": "logical_cloze"},
        )
        invalid = await client.post(
            "/imports/paired",
            files={
                "question_file": ("q.pdf", b"%PDF-q"),
                "answer_file": ("a.pdf", b"%PDF-a"),
            },
            data={
                "category_parent_id": "judgment",
                "category_child_id": "logical_cloze",
            },
        )

    assert response.status_code == 200
    assert invalid.status_code == 422
    assert invalid.json() == {"detail": "invalid_category_scope"}
    assert response.json() == {
        "job_id": "job",
        "status": "completed",
        "parents": 1,
        "chunks": 1,
        "assets": 0,
        "issues": [],
    }
    repo.stage.assert_awaited_once_with(parents, chunks, [])
    repo.claim.assert_awaited_once_with("job")
    providers.index.assert_awaited_once_with(chunks)
    repo.finish.assert_awaited_once_with("job", claim_token="lease")
