"""记录模型和 HTTP 阶段的元数据，供本地 Agent 排障。"""

import json
import logging
from contextvars import ContextVar
from time import monotonic
from uuid import uuid4

import httpx
from langchain.agents.middleware import AgentMiddleware

logger = logging.getLogger(__name__)
_call_id: ContextVar[str | None] = ContextVar("model_diagnostic_call_id", default=None)


async def log_model_request(request: httpx.Request) -> None:
    call_id = _call_id.get() or uuid4().hex[:12]
    started = monotonic()
    request.extensions["rag_model_timing"] = (call_id, started)
    try:
        body = request.content
        data = json.loads(body)
    except (httpx.RequestNotRead, ValueError):
        logger.info("model HTTP request call_id=%s body_size=unknown", call_id)
    else:
        data = data if isinstance(data, dict) else {}
        messages = data.get("messages") or []
        logger.info(
            "model HTTP request call_id=%s bytes=%d messages=%d tool_messages=%d "
            "tool_schemas=%d stream=%s",
            call_id,
            len(body),
            len(messages),
            sum(isinstance(m, dict) and m.get("role") == "tool" for m in messages),
            len(data.get("tools") or []),
            data.get("stream", False),
        )

    previous_trace = request.extensions.get("trace")

    async def trace(event, info):
        if event.endswith(".failed"):
            logger.warning(
                "model transport failed call_id=%s phase=%s error_type=%s elapsed_ms=%.0f",
                call_id,
                event,
                type(info.get("exception")).__name__,
                (monotonic() - started) * 1000,
            )
        elif event.endswith(
            (
                "connect_tcp.started",
                "start_tls.started",
                "receive_response_headers.started",
            )
        ):
            logger.info("model transport call_id=%s phase=%s", call_id, event)
        if previous_trace is not None:
            await previous_trace(event, info)

    request.extensions["trace"] = trace


async def log_model_response(response: httpx.Response) -> None:
    call_id, started = response.request.extensions["rag_model_timing"]
    request_id = response.headers.get("x-request-id") or response.headers.get(
        "x-dashscope-request-id"
    )
    logger.info(
        "model HTTP headers call_id=%s status=%d header_wait_ms=%.0f request_id=%r",
        call_id,
        response.status_code,
        (monotonic() - started) * 1000,
        request_id[:100] if request_id else None,
    )


def _error_chain(error: Exception) -> str:
    kinds = []
    while error is not None and len(kinds) < 8:
        kinds.append(type(error).__name__)
        error = error.__cause__ or error.__context__
    return " > ".join(kinds)


class ModelDiagnosticsMiddleware(AgentMiddleware):
    """关联同一次模型调用的请求、响应头和最终结果。"""

    async def awrap_model_call(self, request, handler):
        call_id = uuid4().hex[:12]
        token = _call_id.set(call_id)
        started = monotonic()
        logger.info("model started call_id=%s", call_id)
        try:
            result = await handler(request)
        except Exception as exc:
            logger.warning(
                "model failed call_id=%s duration_ms=%.0f chain=%s",
                call_id,
                (monotonic() - started) * 1000,
                _error_chain(exc),
            )
            raise
        else:
            usage = [
                {
                    key: msg.usage_metadata.get(key)
                    for key in ("input_tokens", "output_tokens")
                }
                for msg in result.result
                if getattr(msg, "usage_metadata", None)
            ]
            logger.info(
                "model completed call_id=%s duration_ms=%.0f usage=%s",
                call_id,
                (monotonic() - started) * 1000,
                usage,
            )
            return result
        finally:
            _call_id.reset(token)
