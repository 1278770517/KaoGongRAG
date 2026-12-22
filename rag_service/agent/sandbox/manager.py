"""管理智能体会话的 OpenSandbox 生命周期。"""

import logging
from collections.abc import Callable
from threading import Lock
from typing import cast

from rag_service.agent.sandbox.open_sandbox_backend import OpenSandboxBackend
from rag_service.agent.sandbox.sandbox_backend_proxy import SandboxBackendProxy

logger = logging.getLogger(__name__)


class SandboxManager:
    """按需创建沙箱，切换稳定代理并在在途调用结束后回收旧实例。"""

    def __init__(self, factory: Callable[[], OpenSandboxBackend] = OpenSandboxBackend):
        self._factory = factory
        self._proxy: SandboxBackendProxy | None = None
        self._retired: list[OpenSandboxBackend] = []
        self._closed = False
        self._lock = Lock()

    def create(self) -> SandboxBackendProxy:
        """创建或返回当前会话的代理。"""
        with self._lock:
            if self._closed:
                raise RuntimeError("Sandbox manager is closed")
            if self._proxy is None:
                self._proxy = SandboxBackendProxy(self._factory())
                logger.info("sandbox attached sandbox_id=%s", self._proxy.id)
            return self._proxy

    def switch(self) -> SandboxBackendProxy:
        """替换底层沙箱并回收旧实例。应从同步线程调用。"""
        with self._lock:
            if self._closed or self._proxy is None:
                raise RuntimeError("Sandbox manager has no active sandbox")
            self._reclaim(self._proxy)
            backend = self._factory()
            previous = self._proxy.replace_backend(backend)
            if previous is not backend:
                self._retired.append(cast(OpenSandboxBackend, previous))
                logger.info(
                    "sandbox switched old_id=%s new_id=%s", previous.id, backend.id
                )
            self._reclaim(self._proxy)
            return self._proxy

    def close(self) -> None:
        """拒绝新调用，等待在途操作并回收所有实例。可重试回收失败。"""
        with self._lock:
            if not self._closed and self._proxy is not None:
                self._retired.append(cast(OpenSandboxBackend, self._proxy.detach()))
            self._closed = True
            if self._proxy is not None:
                self._reclaim(self._proxy)

    def _reclaim(self, proxy: SandboxBackendProxy) -> None:
        failures = []
        remaining = []
        for backend in self._retired:
            try:
                proxy.wait_until_idle(backend)
                backend.close()
            except Exception as exc:  # noqa: BLE001 - 回收其他实例后统一抛出
                remaining.append(backend)
                failures.append(exc)
                logger.warning(
                    "sandbox reclaim failed sandbox_id=%s error_type=%s",
                    backend.id,
                    type(exc).__name__,
                )
            else:
                logger.info("sandbox reclaimed sandbox_id=%s", backend.id)
        self._retired = remaining
        if failures:
            raise ExceptionGroup("Failed to reclaim retired sandboxes", failures)


class SessionSandboxManager:
    """在同一服务进程内按已授权的用户和对话隔离沙箱。"""

    def __init__(self, factory: Callable[[], OpenSandboxBackend] = OpenSandboxBackend):
        self._factory = factory
        self._sessions: dict[tuple[str, str], SandboxManager] = {}
        self._lock = Lock()

    @staticmethod
    def _key(user_id: str, thread_id: str) -> tuple[str, str]:
        if not user_id.strip() or not thread_id.strip():
            raise ValueError("user_id and thread_id are required")
        return user_id, thread_id

    def create(self, user_id: str, thread_id: str) -> SandboxBackendProxy:
        """在服务层校验对话归属后调用，按需创建或复用当前沙箱。"""
        key = self._key(user_id, thread_id)
        with self._lock:
            manager = self._sessions.get(key)
            if manager is None:
                manager = SandboxManager(self._factory)
                self._sessions[key] = manager
        return manager.create()

    def switch(self, user_id: str, thread_id: str) -> SandboxBackendProxy:
        """切换指定对话的沙箱。该对话须已创建沙箱。"""
        key = self._key(user_id, thread_id)
        with self._lock:
            manager = self._sessions[key]
        return manager.switch()

    def close(self, user_id: str, thread_id: str) -> None:
        """回收指定对话的沙箱，失败时保留管理器以便重试。"""
        key = self._key(user_id, thread_id)
        with self._lock:
            manager = self._sessions.get(key)
        if manager is None:
            return
        manager.close()
        with self._lock:
            if self._sessions.get(key) is manager:
                del self._sessions[key]
