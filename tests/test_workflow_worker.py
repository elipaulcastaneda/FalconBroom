import multiprocessing
import os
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
