import multiprocessing
import asyncio
import os
import hashlib
import secrets
from pathlib import Path

import pytest

from fbroom import desktop_vault, main as fb
from fbroom import workflow_worker


def _reset_vault(monkeypatch):
    monkeypatch.setattr(desktop_vault, "_root", None)
    monkeypatch.setattr(desktop_vault, "_master_key", None)
    monkeypatch.setattr(desktop_vault, "_cloud_mode", False)


def _hold_schedule_guard(entered, release):
    with fb._automatic_tick_guard():
        entered.set()
        release.wait(10)


def test_worker_waits_for_cloud_migration_before_running(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "0")
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")

    with pytest.raises(RuntimeError, match="migration has not completed"):
        workflow_worker.run_once()


def test_persistent_worker_purges_helper_requests_when_deletion_worker_is_disabled(
    tmp_path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "0")
    monkeypatch.setenv("FALCONBROOM_ACCOUNT_DELETION_ENABLED", "0")
    monkeypatch.setenv("DATA_ENC_KEY", "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    desktop_vault.mark_cloud_migration_complete()
    monkeypatch.setattr(fb, "_restore_cloud_deletion_tombstones", lambda: 0)
    monkeypatch.setattr(workflow_worker, "run_once", lambda: (0, 0))
    purges = []
    monkeypatch.setattr(
        fb, "_purge_expired_local_helper_cleanup_requests",
        lambda: purges.append("purged") or 0,
    )

    async def deletion_disabled():
        return "disabled"

    monkeypatch.setattr(workflow_worker, "poll_deletion_worker_once", deletion_disabled)
    stop = asyncio.Event()

    async def stop_after_cycle(awaitable, timeout):
        awaitable.close()
        stop.set()
        raise asyncio.TimeoutError

    monkeypatch.setattr(workflow_worker.asyncio, "wait_for", stop_after_cycle)
    asyncio.run(workflow_worker.serve(stop))

    assert purges == ["purged"]


def test_worker_executes_schedules_in_owner_scoped_workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "0")
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    (Path("data") / "recipes").mkdir(parents=True)
    user_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    fb._write_record(Path("data") / "recipes" / "workflowauto_worker.json", {
        "type": "reusable_workflow_automatic_schedule",
        "owner": {"user_id": user_id},
    })
    desktop_vault.mark_cloud_migration_complete()
    observed = {}

    def run_schedule(request, spec=None):
        observed["user"] = request.state.desktop_verified_user
        observed["expected_account"] = request.headers["x-falconbroom-expected-account"]
        observed["workspace"] = desktop_vault.current_workspace()
        observed["workspace_existed"] = observed["workspace"].is_dir()
        return {"schedule": {"id": "workflowauto_worker"}}

    monkeypatch.setattr(fb, "_run_due_automatic_workflow", run_schedule)

    assert workflow_worker.run_once() == (1, 0)
    assert observed["user"] == {"id": user_id}
    assert observed["expected_account"] == user_id
    assert observed["workspace_existed"]
    assert not observed["workspace"].exists()


def test_schedule_worker_releases_account_lock_when_blocked_or_failed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    user_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    gate = fb.account_deletion_gate
    gate.write_account_state(user_id, "deletion_1")
    assert workflow_worker._run_schedule_for_account({"id": user_id}) is None

    gate.clear_pending_account_state(user_id, "deletion_1")
    monkeypatch.setattr(
        fb,
        "_run_due_automatic_workflow",
        lambda request: (_ for _ in ()).throw(RuntimeError("schedule failure")),
    )
    with pytest.raises(RuntimeError, match="schedule failure"):
        workflow_worker._run_schedule_for_account({"id": user_id})

    deletion_lock = gate.AccountWriteLock(user_id)
    deletion_lock.acquire(exclusive=True)
    deletion_lock.release()


def test_worker_finalizes_encrypted_deletion_recovery_after_remote_completion(
    tmp_path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    user_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    local_id = "cloud_deletion_" + "b" * 32
    remote_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    token = secrets.token_hex(32)
    fb._save_cloud_deletion_job({
        "id": local_id,
        "user_id": user_id,
        "email": "test@example.invalid",
        "recovery_token": token,
        "recovery_hash": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "status": "ready",
        "local_status": "completed",
        "supabase_job_id": remote_id,
    })
    fb.account_deletion_gate.write_account_state(user_id, local_id)
    calls = []

    async def edge_request(config, body, token=None):
        calls.append(body["action"])
        return 200, {"job_id": remote_id, "status": "completed"}

    monkeypatch.setattr(fb, "_account_deletion_edge_request", edge_request)

    asyncio.run(workflow_worker._reconcile_deletion_jobs({"project_url": "https://project.invalid"}))

    record = fb._read_cloud_deletion_job(local_id)
    assert calls == ["status"]
    assert record["status"] == "completed"
    assert "user_id" not in record
    assert "recovery_token" not in record
    assert fb.account_deletion_gate.read_account_state(user_id)["status"] == "completed"


def test_worker_retries_local_completion_ack_from_encrypted_recovery_state(
    tmp_path, monkeypatch,
):
    monkeypatch.chdir(tmp_path)
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    user_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    local_id = "cloud_deletion_" + "c" * 32
    remote_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    token = secrets.token_hex(32)
    recovery_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    fb._save_cloud_deletion_job({
        "id": local_id,
        "user_id": user_id,
        "email": "test@example.invalid",
        "recovery_token": token,
        "recovery_hash": recovery_hash,
        "status": "awaiting_local",
        "local_status": "completed",
        "supabase_job_id": remote_id,
    })
    fb.account_deletion_gate.write_account_state(user_id, local_id)
    calls = []

    async def edge_request(config, body, token=None):
        calls.append(("status", body))
        return 200, {"job_id": remote_id, "status": "awaiting_local"}

    async def worker_request(config, body):
        calls.append(("ack", body))
        return {"status": "accepted", "job_id": remote_id}

    monkeypatch.setattr(fb, "_account_deletion_edge_request", edge_request)
    monkeypatch.setattr(fb, "_account_deletion_worker_request", worker_request)

    asyncio.run(workflow_worker._reconcile_deletion_jobs({"project_url": "https://project.invalid"}))

    assert calls[0][0] == "status"
    assert calls[1] == ("ack", {
        "user_id": user_id,
        "job_id": remote_id,
        "recovery_hash": recovery_hash,
    })
    assert fb._read_cloud_deletion_job(local_id)["status"] == "ready"


def test_worker_completes_local_cleanup_after_api_restart(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    user_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    local_id = "cloud_deletion_" + "d" * 32
    remote_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    token = secrets.token_hex(32)
    recovery_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    fb._save_cloud_deletion_job({
        "id": local_id,
        "user_id": user_id,
        "email": "test@example.invalid",
        "recovery_token": token,
        "recovery_hash": recovery_hash,
        "status": "starting",
        "local_status": "pending",
        "supabase_job_id": remote_id,
    })
    fb.account_deletion_gate.write_account_state(user_id, local_id)
    user_file = Path("data/users") / f"{user_id}.json"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("{}", encoding="utf-8")
    cleanup = []
    acknowledgements = []
    monkeypatch.setattr(fb, "_check_desktop_deletion_ownership", lambda: None)
    monkeypatch.setattr(fb, "_check_desktop_deletion_auxiliary_ownership", lambda uid: None)
    monkeypatch.setattr(fb, "_delete_local_user_data", lambda uid, email: cleanup.append((uid, email)))

    async def edge_request(config, body, token=None):
        return 200, {"job_id": remote_id, "status": "awaiting_local"}

    async def worker_request(config, body):
        acknowledgements.append(body)
        return {"status": "accepted", "job_id": remote_id}

    monkeypatch.setattr(fb, "_account_deletion_edge_request", edge_request)
    monkeypatch.setattr(fb, "_account_deletion_worker_request", worker_request)
    asyncio.run(workflow_worker._reconcile_deletion_jobs({"project_url": "https://project.invalid"}))

    record = fb._read_cloud_deletion_job(local_id)
    assert cleanup == [(user_id, "test@example.invalid")]
    assert acknowledgements == [{
        "user_id": user_id,
        "job_id": remote_id,
        "recovery_hash": recovery_hash,
    }]
    assert not user_file.exists()
    assert record["local_status"] == "completed"
    assert record["status"] == "ready"


@pytest.mark.skipif(os.name != "posix", reason="Cross-process flock is used on the production Linux host")
def test_api_and_worker_share_cross_process_schedule_lock(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _reset_vault(monkeypatch)
    desktop_vault.initialize_cloud(Path("data"), "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
    context = multiprocessing.get_context("fork")
    entered = context.Event()
    release = context.Event()
    process = context.Process(target=_hold_schedule_guard, args=(entered, release))
    process.start()
    try:
        assert entered.wait(5)
        with pytest.raises(fb.AutomaticScheduleBusy):
            with fb._automatic_tick_guard():
                pass
    finally:
        release.set()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join(5)
    assert process.exitcode == 0
