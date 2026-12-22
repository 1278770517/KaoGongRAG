import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import AsyncMock, Mock

import pytest

from rag_service.agent.sandbox.manager import SandboxManager


def test_switch_routes_new_calls_while_old_backend_drains():
    entered, finish, swapped = Event(), Event(), Event()
    old, new = Mock(id="old"), Mock(id="new")

    def execute_old(command):
        entered.set()
        assert finish.wait(5)
        return command

    old.execute.side_effect = execute_old
    manager = SandboxManager(Mock(side_effect=[old, new]))
    proxy = manager.create()
    replace = proxy.replace_backend

    def signal_swap(backend):
        previous = replace(backend)
        swapped.set()
        return previous

    proxy.replace_backend = signal_swap
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(proxy.execute, "old command")
        try:
            assert entered.wait(2)
            switching = pool.submit(manager.switch)
            assert swapped.wait(2)
            assert proxy.execute("new command") is new.execute.return_value
            old.close.assert_not_called()
        finally:
            finish.set()
        assert pending.result(timeout=2) == "old command"
        assert switching.result(timeout=2) is proxy
    old.close.assert_called_once()
    manager.close()
    manager.close()
    new.close.assert_called_once()
    with pytest.raises(RuntimeError):
        proxy.execute("after close")


def test_failed_creation_leaves_current_backend_and_cleanup_can_retry():
    old, new = Mock(id="old"), Mock(id="new")
    factory = Mock(side_effect=[old, RuntimeError("create"), new])
    manager = SandboxManager(factory)
    proxy = manager.create()
    assert manager.create() is proxy
    with pytest.raises(RuntimeError, match="create"):
        manager.switch()
    assert proxy.id == "old"
    old.close.assert_not_called()
    old.close.side_effect = [RuntimeError("release"), None]
    with pytest.raises(ExceptionGroup, match="retired"):
        manager.switch()
    assert proxy.id == "new"
    manager.close()
    assert old.close.call_count == 2
    new.close.assert_called_once()


@pytest.mark.asyncio
async def test_cancelled_waiter_keeps_backend_alive_until_execution_finishes():
    started, finish = asyncio.Event(), asyncio.Event()
    old, new = Mock(id="old"), Mock(id="new")

    async def execute_old(command):
        started.set()
        await finish.wait()
        old.close.assert_not_called()

    old.aexecute = AsyncMock(side_effect=execute_old)
    manager = SandboxManager(Mock(side_effect=[old, new]))
    proxy = manager.create()
    pending = asyncio.create_task(proxy.aexecute("run"))
    await asyncio.wait_for(started.wait(), 2)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    switching = asyncio.create_task(asyncio.to_thread(manager.switch))
    try:
        async with asyncio.timeout(2):
            while proxy.id != "new":
                await asyncio.sleep(0)
        old.close.assert_not_called()
    finally:
        finish.set()
        await asyncio.wait_for(switching, 2)
    old.close.assert_called_once()
    manager.close()
