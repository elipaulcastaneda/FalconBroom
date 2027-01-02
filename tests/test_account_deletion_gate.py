import threading
import asyncio

import pytest

from fbroom import account_deletion_gate as gate


def test_exclusive_deletion_lock_waits_for_authenticated_request(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    request_lock = gate.AccountWriteLock("account-a")
    request_lock.acquire(exclusive=False)
    result = []

    def delete():
        deletion_lock = gate.AccountWriteLock("account-a")
        try:
            deletion_lock.acquire(exclusive=True, timeout=0.15)
        except TimeoutError:
            result.append("blocked")
        else:
            result.append("acquired")
            deletion_lock.release()

    thread = threading.Thread(target=delete)
    thread.start()
    thread.join(timeout=2)
    request_lock.release()
    assert not thread.is_alive()
    assert result == ["blocked"]

    deletion_lock = gate.AccountWriteLock("account-a")
    deletion_lock.acquire(exclusive=True, timeout=0.15)
    deletion_lock.release()


def test_pending_state_blocks_requests_and_only_matching_job_can_clear(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert not gate.account_is_blocked("account-a")

    gate.write_account_state("account-a", "deletion_1")

    assert gate.account_is_blocked("account-a")
    with pytest.raises(gate.AccountDeletionGateError, match="different"):
        gate.write_account_state("account-a", "deletion_2")
    with pytest.raises(gate.AccountDeletionGateError, match="cannot be cleared"):
        gate.clear_pending_account_state("account-a", "deletion_2")

    gate.clear_pending_account_state("account-a", "deletion_1")
    assert not gate.account_is_blocked("account-a")


def test_completed_tombstone_remains_blocking(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    gate.write_account_state("account-a", "deletion_1", "completed")
    assert gate.account_is_blocked("account-a")


def test_corrupt_or_redirected_account_state_fails_closed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = gate.account_state_path("account-a")
    state.write_text("{", encoding="utf-8")
    with pytest.raises(gate.AccountDeletionGateError, match="unreadable"):
        gate.account_is_blocked("account-a")


def test_request_lock_is_held_through_response_background_work(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    observed = []
    observed_after_body = []

    def try_lock():
        result = []

        def contender():
            lock = gate.AccountWriteLock("account-a")
            try:
                lock.acquire(exclusive=True, timeout=0.15)
            except TimeoutError:
                result.append("blocked")
            else:
                result.append("acquired")
                lock.release()

        thread = threading.Thread(target=contender)
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive()
        return result[0]

    async def app(scope, receive, send):
        lock = gate.AccountWriteLock("account-a")
        lock.acquire(exclusive=False)
        scope["state"]["account_write_lock"] = lock
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"done", "more_body": False})
        observed_after_body.append(try_lock())

    async def send(message):
        if message["type"] == "http.response.body":
            observed.append(try_lock())

    scope = {"type": "http", "state": {}}
    asyncio.run(gate.AccountRequestLockMiddleware(app)(scope, lambda: None, send))

    assert observed == ["blocked"]
    assert observed_after_body == ["blocked"]
    assert try_lock() == "acquired"
