from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from rag_service.agent.sandbox import SessionSandboxManager
from rag_service.agent.sandbox.open_sandbox_backend import SandboxHealthError


def test_create_switch_and_close_are_scoped_to_user_and_thread():
    first, second, other_user, replacement = [
        Mock(id=identity) for identity in ("first", "second", "other", "replacement")
    ]
    manager = SessionSandboxManager(
        Mock(side_effect=[first, second, other_user, replacement])
    )
    proxy = manager.create("alice", "thread-1")
    assert manager.create("alice", "thread-1") is proxy
    second_proxy = manager.create("alice", "thread-2")
    other_proxy = manager.create("bob", "thread-1")
    assert manager.switch("alice", "thread-1") is proxy
    assert proxy.id == "replacement"
    first.close.assert_called_once()
    manager.close("alice", "thread-1")
    replacement.close.assert_called_once()
    assert second_proxy.id == "second"
    assert other_proxy.id == "other"
    with pytest.raises(KeyError):
        manager.switch("alice", "thread-1")


def test_same_thread_creation_is_deduplicated_without_blocking_other_threads():
    creating, finish = Event(), Event()
    slow, other = Mock(id="slow"), Mock(id="other")

    def create_slow():
        creating.set()
        assert finish.wait(5)
        return slow

    factory = Mock(side_effect=[None, None])
    factory.side_effect = lambda: create_slow() if factory.call_count == 1 else other
    manager = SessionSandboxManager(factory)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(manager.create, "alice", "thread-1")
        try:
            assert creating.wait(2)
            duplicate = pool.submit(manager.create, "alice", "thread-1")
            independent = pool.submit(manager.create, "bob", "thread-1")
            assert independent.result(timeout=2).id == "other"
        finally:
            finish.set()
        assert first.result(timeout=2) is duplicate.result(timeout=2)
    assert factory.call_count == 2


def test_expired_session_is_restored_once_before_switching_proxy():
    old, new = Mock(id="old"), Mock(id="new")
    factory = Mock(side_effect=[old, new])
    restore = Mock()
    manager = SessionSandboxManager(factory, prepare=restore)
    proxy = manager.ensure_ready("alice", "thread-1")
    old.check_health.side_effect = SandboxHealthError(expired=True)

    def prepare_candidate(backend, user, thread):
        assert (backend, user, thread) == (new, "alice", "thread-1")
        assert proxy.id == "old"

    restore.side_effect = prepare_candidate
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(manager.ensure_ready, "alice", "thread-1") for _ in range(2)]
        assert all(future.result(timeout=5) is proxy for future in futures)
    assert proxy.id == "new"
    assert factory.call_count == 2
    old.close.assert_called_once()


def test_temporary_health_failure_keeps_binding():
    backend = Mock(id="active")
    factory = Mock(return_value=backend)
    manager = SessionSandboxManager(factory)
    proxy = manager.ensure_ready("alice", "thread-1")
    backend.check_health.side_effect = SandboxHealthError()
    with pytest.raises(SandboxHealthError, match="暂时不可用"):
        manager.ensure_ready("alice", "thread-1")
    assert proxy.id == "active"
    factory.assert_called_once()


def test_prewarmed_instance_is_consumed_by_only_one_session():
    factory = Mock(side_effect=[Mock(id="warm"), Mock(id="cold")])
    manager = SessionSandboxManager(factory)
    manager.prewarm()
    assert manager.ensure_ready("alice", "same-thread").id == "warm"
    assert manager.ensure_ready("bob", "same-thread").id == "cold"
