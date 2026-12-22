"""为 Deep Agents 提供可更换底层实例的沙箱后端。"""

import asyncio
from collections import Counter
from functools import wraps
from inspect import iscoroutinefunction
from threading import Condition

from deepagents.backends.sandbox import BaseSandbox

from rag_service.agent.sandbox.open_sandbox_backend import OpenSandboxBackend


def _delegate(method):
    """保留协议签名，每次调用只读取一次当前后端。"""
    name = method.__name__
    if iscoroutinefunction(method):

        @wraps(method, updated=())
        async def call_async(self, *args, **kwargs):
            backend = self._begin_operation()

            async def invoke():
                try:
                    return await getattr(backend, name)(*args, **kwargs)
                finally:
                    self._end_operation(backend)

            task = asyncio.create_task(invoke())
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # 底层同步 SDK 的工作线程仍可能在运行。
                task.add_done_callback(_consume_exception)
                raise

        return call_async

    @wraps(method, updated=())
    def call(self, *args, **kwargs):
        backend = self._begin_operation()
        try:
            return getattr(backend, name)(*args, **kwargs)
        finally:
            self._end_operation(backend)

    return call


def _consume_exception(task: asyncio.Task) -> None:
    if not task.cancelled():
        task.exception()


class SandboxBackendProxy(BaseSandbox):
    """代理对象保持稳定，id 始终指向当前沙箱实例。"""

    def __init__(self, backend: BaseSandbox) -> None:
        self._backend: BaseSandbox | None = backend
        self._condition = Condition()
        self._active: Counter[int] = Counter()

    def _current_backend(self) -> BaseSandbox:
        with self._condition:
            if self._backend is None:
                raise RuntimeError("Sandbox backend has been detached")
            return self._backend

    def _begin_operation(self) -> BaseSandbox:
        with self._condition:
            backend = self._current_backend()
            self._active[id(backend)] += 1
            return backend

    def _end_operation(self, backend: BaseSandbox) -> None:
        with self._condition:
            key = id(backend)
            self._active[key] -= 1
            if not self._active[key]:
                del self._active[key]
                self._condition.notify_all()

    def wait_until_idle(self, backend: BaseSandbox) -> None:
        """等待已切出的实例完成所有调用。"""
        with self._condition:
            if backend is self._backend:
                raise ValueError("Detach backend before waiting for it to drain")
            self._condition.wait_for(lambda: id(backend) not in self._active)

    def detach(self) -> BaseSandbox:
        """停止接收新调用并返回最后一个后端。"""
        with self._condition:
            previous = self._current_backend()
            self._backend = None
            return previous

    def replace_backend(self, backend: BaseSandbox) -> BaseSandbox:
        """原子替换并返回旧后端。调用方须等旧操作结束后再回收旧实例。"""
        with self._condition:
            previous = self._current_backend()
            self._backend = backend
            return previous

    @property
    def id(self) -> str:
        return self._current_backend().id

    @property
    def enable_capture_offload(self) -> bool:
        return self._current_backend().enable_capture_offload

    check_health = _delegate(OpenSandboxBackend.check_health)
    execute = _delegate(BaseSandbox.execute)
    aexecute = _delegate(BaseSandbox.aexecute)
    execute_with_offload = _delegate(BaseSandbox.execute_with_offload)
    aexecute_with_offload = _delegate(BaseSandbox.aexecute_with_offload)
    ls = _delegate(BaseSandbox.ls)
    als = _delegate(BaseSandbox.als)
    read = _delegate(BaseSandbox.read)
    aread = _delegate(BaseSandbox.aread)
    grep = _delegate(BaseSandbox.grep)
    agrep = _delegate(BaseSandbox.agrep)
    glob = _delegate(BaseSandbox.glob)
    aglob = _delegate(BaseSandbox.aglob)
    write = _delegate(BaseSandbox.write)
    awrite = _delegate(BaseSandbox.awrite)
    edit = _delegate(BaseSandbox.edit)
    aedit = _delegate(BaseSandbox.aedit)
    delete = _delegate(BaseSandbox.delete)
    adelete = _delegate(BaseSandbox.adelete)
    upload_files = _delegate(BaseSandbox.upload_files)
    aupload_files = _delegate(BaseSandbox.aupload_files)
    download_files = _delegate(BaseSandbox.download_files)
    adownload_files = _delegate(BaseSandbox.adownload_files)
