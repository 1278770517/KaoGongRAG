"""Deep Agents 的私有 OpenSandbox 后端，使用 with OpenSandboxBackend() 管理实例。"""

import json
import logging
import os
import time
from collections import Counter
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import wraps
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from uuid import uuid4

import httpx
from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox
from dotenv import dotenv_values
from opensandbox import SandboxSync
from opensandbox.config import ConnectionConfigSync
from opensandbox.exceptions.sandbox import SandboxApiException, SandboxException
from opensandbox.models.execd import RunCommandOpts

DEFAULT_IMAGE = "sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/code-interpreter:v1.0.2"
PROJECT_ROOT = Path(__file__).resolve().parents[3]
LOG_PATH = PROJECT_ROOT / "output" / "logs" / "open_sandbox.jsonl"
_logger = logging.getLogger(__name__ + ".operations")
_log_lock = Lock()


class SandboxHealthError(RuntimeError):
    """供对话服务转换为 PRD 约定的错误响应。"""

    def __init__(self, *, expired: bool = False):
        self.code = "sandbox_expired" if expired else "sandbox_unavailable"
        self.status_code = 409 if expired else 503
        super().__init__("沙箱已过期或被回收。" if expired else "沙箱暂时不可用。")


def _configure_logging() -> None:
    """首次创建沙箱时配置独立日志，避免重复添加处理器。"""
    with _log_lock:
        if _logger.handlers:
            return
        _logger.setLevel(logging.INFO)
        _logger.propagate = False
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
        except OSError:
            handler = logging.StreamHandler()
            logging.getLogger(__name__).warning("沙箱日志文件不可写，改用标准错误输出")
        _logger.addHandler(handler)


def _monitor(operation: str):
    """每次调用用同一标识关联开始与结束，只记录操作元数据。"""

    def decorate(method):
        @wraps(method)
        def monitored(self, *args, **kwargs):
            if operation == "create":
                _configure_logging()
            event = {
                "operation": operation,
                "operation_id": uuid4().hex,
                "sandbox_id": None if operation == "create" else self.id,
            }

            def emit(status, level=logging.INFO):
                event.update(
                    timestamp=datetime.now(UTC).isoformat(timespec="milliseconds"),
                    level=logging.getLevelName(level),
                    status=status,
                )
                _logger.log(level, json.dumps(event, ensure_ascii=False))

            if operation == "execute" and isinstance(kwargs.get("timeout"), int):
                event["timeout_s"] = kwargs.get("timeout")
            emit("started")
            start = time.monotonic()
            try:
                result = method(self, *args, **kwargs)
            except Exception as exc:
                event["duration_ms"] = round((time.monotonic() - start) * 1000)
                event["error_type"] = type(exc).__name__
                if isinstance(exc, SandboxApiException):
                    event["http_status"] = exc.status_code
                emit("failed", logging.ERROR)
                raise

            event["duration_ms"] = round((time.monotonic() - start) * 1000)
            status = "success"
            if operation == "create":
                event["sandbox_id"] = self.id
            elif operation == "execute":
                event["exit_code"] = result.exit_code
                if result.exit_code != 0:
                    status = "failed" if result.exit_code is not None else "unknown"
            elif operation in ("upload", "download"):
                errors = Counter(item.error for item in result if item.error)
                event.update(file_count=len(result), errors=errors)
                if errors:
                    status = "failed" if errors.total() == len(result) else "partial"
            emit(status, logging.INFO if status == "success" else logging.WARNING)
            return result

        return monitored

    return decorate


def _file_error(exc: SandboxException) -> str:
    message = str(exc).lower()
    status = getattr(exc, "status_code", None)
    if "is a directory" in message:
        return "is_directory"
    if status == 404 or "no such file" in message:
        return "file_not_found"
    if status in (401, 403) or "permission denied" in message:
        return "permission_denied"
    if status == 400 or "not a directory" in message:
        return "invalid_path"
    return type(exc).__name__


class OpenSandboxBackend(BaseSandbox):
    """每个后端独占一个沙箱，适合同一会话内的多个工具调用。"""

    @_monitor("create")
    def __init__(
        self,
        *,
        domain: str | None = None,
        image: str = DEFAULT_IMAGE,
        api_key: str | None = None,
        lifetime: timedelta = timedelta(minutes=10),
    ):
        env = dotenv_values(PROJECT_ROOT / ".env")
        domain = domain or os.getenv("SANDBOX_API_URL") or env.get("SANDBOX_API_URL")
        if not domain:
            raise ValueError("请配置 SANDBOX_API_URL 或指定 domain")
        if api_key is None:
            api_key = os.getenv("SANDBOX_API_KEY") or env.get("SANDBOX_API_KEY")

        with ExitStack() as resources:
            transport = httpx.HTTPTransport(limits=httpx.Limits(max_connections=20))
            resources.callback(transport.close)
            config = ConnectionConfigSync(
                domain=domain.rstrip("/"),
                api_key=api_key,
                use_server_proxy=True,
                request_timeout=timedelta(seconds=60),
                transport=transport,
            )
            self._sandbox = SandboxSync.create(
                image=image, timeout=lifetime, connection_config=config
            )
            resources.callback(self._sandbox.close)
            self._resources = resources.pop_all()
        self._closed = False

    @_monitor("kill")
    def _kill(self) -> None:
        try:
            self._sandbox.kill()
        except SandboxApiException as exc:
            if exc.status_code != 404:
                raise

    def close(self) -> None:
        """先销毁远端实例，再关闭客户端和自建连接池。可重复调用。"""
        if not self._closed:
            self._kill()
            self._closed = True
            self._resources.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    @property
    def id(self) -> str:
        return self._sandbox.id

    @_monitor("health")
    def check_health(self) -> None:
        """探测执行端。探测失败时查询实例状态以识别过期或回收。"""
        if self._sandbox.is_healthy():
            return
        try:
            info = self._sandbox.get_info()
        except SandboxApiException as exc:
            raise SandboxHealthError(expired=exc.status_code == 404) from exc
        except SandboxException as exc:
            raise SandboxHealthError() from exc
        raise SandboxHealthError(
            expired=info.status.state.upper() in {"EXPIRED", "TERMINATED"}
        )

    @_monitor("execute")
    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if timeout is not None and timeout < 0:
            raise ValueError("timeout 必须为非负秒数")
        opts = RunCommandOpts(timeout=timedelta(seconds=timeout) if timeout else None)
        result = self._sandbox.commands.run(command, opts=opts)
        stderr = "\n".join(line.text.rstrip("\n") for line in result.logs.stderr)
        output = "\n".join(part for part in (result.text, stderr) if part)
        if result.error and not stderr:
            detail = "\n".join(result.error.traceback) or result.error.value
            output = f"{output}\n{result.error.name}: {detail}".lstrip("\n")
        return ExecuteResponse(output=output, exit_code=result.exit_code)

    @_monitor("upload")
    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses = []
        for path, data in files:
            response = FileUploadResponse(path=path)
            if not path or "\x00" in path:
                response.error = "invalid_path"
            else:
                try:
                    self._sandbox.files.write_file(path, data, mode=644)
                except SandboxException as exc:
                    response.error = _file_error(exc)
            responses.append(response)
        return responses

    @_monitor("download")
    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses = []
        for path in paths:
            response = FileDownloadResponse(path=path)
            if not path or "\x00" in path:
                response.error = "invalid_path"
            else:
                try:
                    response.content = self._sandbox.files.read_bytes(path)
                except SandboxException as exc:
                    response.error = _file_error(exc)
                    # 部分 execd 版本读取目录时报 HTTP 500，需查询元数据确认类型。
                    if isinstance(exc, SandboxApiException) and exc.status_code == 500:
                        try:
                            info = self._sandbox.files.get_file_info([path]).get(path)
                        except SandboxException:
                            info = None
                        if info and info.entry_type == "directory":
                            response.error = "is_directory"
            responses.append(response)
        return responses
