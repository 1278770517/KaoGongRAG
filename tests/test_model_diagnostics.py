import logging
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APITimeoutError

from rag_service.agent.model_diagnostics import (
    ModelDiagnosticsMiddleware,
    log_model_request,
    log_model_response,
)


@pytest.mark.asyncio
async def test_model_http_logs_metadata_without_contents(caplog):
    caplog.set_level(logging.INFO)

    async def reply(request):
        await request.extensions["trace"]("http11.receive_response_headers.started", {})
        return httpx.Response(200, headers={"x-request-id": "request-demo"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(reply),
        event_hooks={"request": [log_model_request], "response": [log_model_response]},
    ) as client:
        response = await client.post(
            "https://example.test/v1/chat/completions",
            headers={"Authorization": "Bearer secret-token"},
            json={"messages": [{"role": "tool", "content": "private-question"}]},
        )

    assert response.is_success
    assert "tool_messages=1" in caplog.text
    assert "phase=http11.receive_response_headers.started" in caplog.text
    assert "status=200" in caplog.text and "request-demo" in caplog.text
    assert "private-question" not in caplog.text and "secret-token" not in caplog.text


@pytest.mark.asyncio
async def test_model_logs_underlying_timeout_type_without_exception_text(caplog):
    request = httpx.Request("POST", "https://example.test")
    error = APITimeoutError(request=request)
    error.__cause__ = httpx.ReadTimeout("private-response")
    with pytest.raises(APITimeoutError):
        await ModelDiagnosticsMiddleware().awrap_model_call(
            None, AsyncMock(side_effect=error)
        )
    assert "APITimeoutError > ReadTimeout" in caplog.text
    assert "private-response" not in caplog.text
