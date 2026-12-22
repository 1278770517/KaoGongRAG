import asyncio
from unittest.mock import Mock

import pytest
from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol
from deepagents.backends.sandbox import BaseSandbox


@pytest.mark.asyncio
async def test_swap_preserves_operations_already_running():
    from rag_service.agent.sandbox import SandboxBackendProxy

    started = asyncio.Event()
    finish = asyncio.Event()
    old = Mock(spec=BaseSandbox, id="old")
    new = Mock(spec=BaseSandbox, id="new")

    async def execute_old(command, *, timeout):
        assert (command, timeout) == ("echo test", 8)
        started.set()
        await finish.wait()
        return ExecuteResponse("old", 0)

    old.aexecute.side_effect = execute_old
    new.aexecute.return_value = ExecuteResponse("new", 0)
    proxy = SandboxBackendProxy(old)
    assert isinstance(proxy, SandboxBackendProtocol)
    pending = asyncio.create_task(proxy.aexecute("echo test", timeout=8))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert proxy.replace_backend(new) is old
        assert proxy.id == "new"
        assert await proxy.aexecute("echo test") == ExecuteResponse("new", 0)
        assert proxy.read("/tmp/report.md") is new.read.return_value
        assert not pending.done()
    finally:
        finish.set()
        assert await asyncio.wait_for(pending, timeout=2) == ExecuteResponse("old", 0)
