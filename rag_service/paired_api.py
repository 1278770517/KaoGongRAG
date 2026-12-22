"""Upload and index a question booklet and its answer booklet as one job."""

import asyncio
import hashlib
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from .categories import FIGURE_SCOPE, resolve_scope

router = APIRouter()
MAX_PDF_BYTES = 100 * 1024 * 1024


def save_pdf(upload: UploadFile, destination: Path) -> None:
    if upload.size is not None and upload.size > MAX_PDF_BYTES:
        raise ValueError("Each PDF must be at most 100 MiB")
    with destination.open("xb") as target:
        header = upload.file.read(5)
        if header != b"%PDF-":
            raise ValueError("Both files must be PDFs")
        target.write(header)
        size = len(header)
        while block := upload.file.read(1024 * 1024):
            size += len(block)
            if size > MAX_PDF_BYTES:
                raise ValueError("Each PDF must be at most 100 MiB")
            target.write(block)


def prepare_upload(question_file, answer_file, asset_root, scope=FIGURE_SCOPE):
    from rag_service.paired import prepare_paired

    # Copy, parse and clean up within one worker operation so cancellation of
    # the await cannot remove files that a worker thread still needs.
    root = Path("output")
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix="paired-") as directory:
        question_path = Path(directory) / "questions.pdf"
        answer_path = Path(directory) / "answers.pdf"
        save_pdf(question_file, question_path)
        save_pdf(answer_file, answer_path)
        try:
            parents, chunks, assets, issues = prepare_paired(
                question_path, answer_path, asset_root, scope=scope
            )
        except RuntimeError as exc:
            # PyMuPDF raises RuntimeError subclasses for unreadable documents.
            if type(exc).__module__.split(".")[0] != "pymupdf":
                raise
            raise ValueError("Unable to read one of the PDFs") from exc

        archive = root / "paired_sources"
        archive.mkdir(exist_ok=True)
        sources = {}
        for role, path in (("questions", question_path), ("answers", answer_path)):
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            destination = archive / f"{digest}.pdf"
            if not destination.exists():
                path.replace(destination)
            sources[role] = {"sha256": digest, "path": destination.as_posix()}
        for parent in parents:
            parent["source_pdfs"] = sources
        return parents, chunks, assets, issues


@router.post("/imports/paired")
async def import_paired(
    request: Request,
    question_file: Annotated[UploadFile, File()],
    answer_file: Annotated[UploadFile, File()],
    retry_failed: Annotated[bool, Form()] = False,
    category_parent_id: Annotated[str | None, Form()] = None,
    category_child_id: Annotated[str | None, Form()] = None,
):
    state = request.app.state
    try:
        scope = (
            FIGURE_SCOPE
            if category_parent_id is None and category_child_id is None
            else resolve_scope("xingce", category_parent_id, category_child_id)
        )
        # AnyIO waits for the worker on cancellation so the form files stay open.
        parents, chunks, assets, issues = await run_in_threadpool(
            prepare_upload, question_file, answer_file, state.settings.asset_root, scope
        )
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc

    counts = {"parents": len(parents), "chunks": len(chunks), "assets": len(assets)}
    if not chunks:
        return {"status": "needs_review", "issues": issues, **counts}

    repo = state.repo
    job_id = await repo.stage(parents, chunks, assets)
    if retry_failed:
        await repo.retry(job_id)
    job = await repo.claim(job_id)
    if job:
        try:
            async with asyncio.timeout(240):
                await state.providers.index(job["chunks"])
        except asyncio.CancelledError:
            # Leave the lease in place for recovery when the write outcome is unknown.
            raise
        except Exception as exc:
            await repo.finish(
                job_id, error=type(exc).__name__, claim_token=job["claim_token"]
            )
            raise HTTPException(503, {"job_id": job_id, "status": "failed"}) from exc
        await repo.finish(job_id, claim_token=job["claim_token"])
    return {**await repo.job_status(job_id), **counts, "issues": issues}
