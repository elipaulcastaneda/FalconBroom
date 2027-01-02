import base64
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fbroom import desktop_vault
from fbroom import main as fb


def _cloud_key():
    import secrets

    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def test_local_helper_pairing_upload_and_snapshot_queue_are_account_scoped(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for folder in ("uploads", "outputs", "recipes", "history", "inspections"):
        (Path("data") / folder).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(desktop_vault, "_root", None)
    monkeypatch.setattr(desktop_vault, "_master_key", None)
    monkeypatch.setattr(desktop_vault, "_cloud_mode", False)
    desktop_vault.initialize_cloud(Path("data"), _cloud_key())
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "0")

    def authenticate(request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        return {"id": f"account-{token}"} if token in {"a", "b"} else None

    monkeypatch.setattr(fb, "_require_auth", authenticate)
    client = TestClient(fb.app)
    headers_a = {
        "Authorization": "Bearer a",
        "X-FalconBroom-Expected-Account": "account-a",
    }
    headers_b = {
        "Authorization": "Bearer b",
        "X-FalconBroom-Expected-Account": "account-b",
    }

    paired = client.post(
        "/desktop/local-folder-helper/pair", headers=headers_a,
        json={"device_name": "test computer"},
    )
    assert paired.status_code == 200, paired.text
    device = paired.json()
    helper_headers = {"Authorization": f"Bearer {device['device_token']}"}
    folder_id = "a" * 32
    registered = client.put(
        "/desktop/local-folder-helper/folders", headers=helper_headers,
        json={"folders": [{"id": folder_id, "name": "Reports"}]},
    )
    assert registered.status_code == 200, registered.text

    upload = client.post(
        "/desktop/local-folder-helper/upload", headers=helper_headers,
        files={"file": ("report.csv", b"name,value\nAlice,1\n", "text/csv")},
    )
    assert upload.status_code == 200, upload.text
    source_path = upload.json()["path"]
    assert desktop_vault.encrypted_path(Path(source_path)).is_file()
    assert fb._require_owned_file(source_path, {"id": "account-a"}) == Path(source_path).resolve()

    monkeypatch.setattr(fb.workflow_large_inputs, "check_resources", lambda paths, input_size=0: None)
    large_upload = client.post(
        "/desktop/local-folder-helper/upload-large-input",
        headers={**helper_headers, "X-FalconBroom-Filename": "large.tsv"},
        content=b"name\tvalue\nAlice\t1\n",
    )
    assert large_upload.status_code == 200, large_upload.text
    large_path = Path(large_upload.json()["path"])
    assert desktop_vault.encrypted_path(large_path).is_file()
    assert fb._require_owned_file(str(large_path), {"id": "account-a"}) == large_path.resolve()
    with pytest.raises(HTTPException) as other_account:
        fb._require_owned_file(str(large_path), {"id": "account-b"})
    assert other_account.value.status_code == 404

    invalid_name = client.post(
        "/desktop/local-folder-helper/upload-large-input",
        headers={**helper_headers, "X-FalconBroom-Filename": "large.xlsx"},
        content=b"not a csv",
    )
    assert invalid_name.status_code == 400
    with monkeypatch.context() as patch:
        patch.setattr(fb.workflow_large_inputs, "max_upload_size", lambda paths: 8)
        oversized = client.post(
            "/desktop/local-folder-helper/upload-large-input",
            headers={**helper_headers, "X-FalconBroom-Filename": "too-large.csv"},
            content=b"123456789",
        )
    assert oversized.status_code == 413
    assert not list(large_path.parent.glob(".*.uploadtmp"))

    failed_paths = []

    def fail_owner_write(path, user):
        failed_paths.append(Path(path))
        raise OSError("simulated metadata write failure")

    with monkeypatch.context() as patch:
        patch.setattr(fb, "_write_file_owner", fail_owner_write)
        failed_upload = client.post(
            "/desktop/local-folder-helper/upload-large-input",
            headers={**helper_headers, "X-FalconBroom-Filename": "failed.csv"},
            content=b"name,value\nAlice,1\n",
        )
    assert failed_upload.status_code == 500
    assert failed_paths
    assert not desktop_vault.encrypted_path(failed_paths[0]).exists()

    sqlite_id = "f" * 32
    registered_sqlite = client.put(
        "/desktop/local-folder-helper/sqlite-databases",
        headers=helper_headers,
        json={"databases": [{"id": sqlite_id, "name": "ledger.db"}]},
    )
    assert registered_sqlite.status_code == 200, registered_sqlite.text
    sqlite_schedule_id = f"workflowauto_{'1' * 32}"
    sqlite_schedule = {
        "id": sqlite_schedule_id,
        "type": "reusable_workflow_automatic_schedule",
        "owner": {"user_id": "account-a"},
        "workflow_id": f"workflow_{'2' * 32}",
        "workflow_name": "SQLite example",
        "workflow_version": 1,
        "inputs": [{"kind": "vault", "path": source_path, "sheet_name": None}],
        "local_helper": {
            "device_id": device["device_id"],
            "sources": [{
                "input_index": 0, "kind": "sqlite", "database_id": sqlite_id,
                "database_name": "ledger.db", "table_name": "transactions",
            }],
        },
        "helper_queue": [],
        "helper_ledger": {},
        "state": "active",
        "next_due": "2099-01-01T00:00:00+00:00",
    }
    fb._write_record(fb.RECIPES_DIR / f"{sqlite_schedule_id}.json", sqlite_schedule)
    removed_sqlite = client.delete(
        f"/desktop/local-folder-helper/sqlite-databases/{sqlite_id}",
        headers=helper_headers,
    )
    assert removed_sqlite.status_code == 200, removed_sqlite.text
    assert removed_sqlite.json()["paused_schedules"] == [sqlite_schedule_id]
    assert fb._read_record(fb.RECIPES_DIR / f"{sqlite_schedule_id}.json")["state"] == "paused"

    schedule_id = f"workflowauto_{'b' * 32}"
    schedule = {
        "id": schedule_id,
        "type": "reusable_workflow_automatic_schedule",
        "owner": {"user_id": "account-a"},
        "workflow_id": f"workflow_{'c' * 32}",
        "workflow_name": "Example",
        "workflow_version": 1,
        "inputs": [{"kind": "vault", "path": source_path, "sheet_name": None}],
        "local_helper": {
            "device_id": device["device_id"],
            "sources": [{"input_index": 0, "folder_id": folder_id, "name": "Reports"}],
        },
        "helper_queue": [],
        "helper_ledger": {},
        "state": "active",
        "next_due": "2099-01-01T00:00:00+00:00",
    }
    fb._write_record(fb.RECIPES_DIR / f"{schedule_id}.json", schedule)
    snapshot = {
        "key": "d" * 64,
        "fingerprint": "e" * 64,
        "input_paths": {"0": source_path},
        "input_names": ["report.csv"],
    }
    queued = client.post(
        f"/desktop/local-folder-helper/schedules/{schedule_id}/snapshots",
        headers=helper_headers, json=snapshot,
    )
    assert queued.status_code == 200, queued.text
    assert queued.json()["queued"] is True
    duplicate = client.post(
        f"/desktop/local-folder-helper/schedules/{schedule_id}/snapshots",
        headers=helper_headers, json=snapshot,
    )
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"] is True

    listed = client.get("/desktop/local-folder-helper/schedules", headers=helper_headers)
    assert listed.status_code == 200
    listed_schedules = {item["id"]: item for item in listed.json()["schedules"]}
    assert listed_schedules[schedule_id]["queued"] == 1

    file_id = "c" * 32
    registered_files = client.put(
        "/desktop/local-folder-helper/files", headers=helper_headers,
        json={"files": [{"id": file_id, "name": "monthly.csv"}]},
    )
    assert registered_files.status_code == 200, registered_files.text
    exact_file_input = fb.ReusableWorkflowAutomaticInputSpec.model_validate({
        "kind": "helper_file", "path": source_path, "sample_path": source_path,
        "helper_device_id": device["device_id"], "helper_file_id": file_id,
    })
    assert exact_file_input.helper_file_id == file_id
    exact_sample_path = Path("data/uploads/exact-file-sample.csv")
    desktop_vault.write_encrypted_bytes(exact_sample_path, b"name,value\nAlice,1\n")
    fb._write_file_owner(exact_sample_path, {"id": "account-a"})
    exact_sample_metadata = exact_sample_path.with_suffix(".json")
    fb._write_record(exact_sample_metadata, {
        "source_kind": "csv", "source_path": str(exact_sample_path),
        "normalized_path": str(exact_sample_path), "path": str(exact_sample_path),
    })
    fb._write_file_owner(exact_sample_metadata, {"id": "account-a"})
    exact_workflow_response = client.post(
        "/desktop/reusable-workflows", headers=headers_a,
        json={"name": "Exact monitored file", "source_path": str(exact_sample_path), "steps": []},
    )
    assert exact_workflow_response.status_code == 200, exact_workflow_response.text
    exact_workflow_id = exact_workflow_response.json()["workflow"]["id"]
    exact_approval = client.post(
        f"/desktop/reusable-workflows/{exact_workflow_id}/approve", headers=headers_a,
        json={"confirm": True},
    )
    assert exact_approval.status_code == 200, exact_approval.text
    delivery_folder_id = "f" * 32
    registered_delivery_folder = client.put(
        "/desktop/local-folder-helper/delivery-folders", headers=helper_headers,
        json={"folders": [{"id": delivery_folder_id, "name": "Processed"}]},
    )
    assert registered_delivery_folder.status_code == 200, registered_delivery_folder.text
    exact_schedule = client.post(
        "/desktop/reusable-workflows/automatic-schedules", headers=headers_a,
        json={
            "workflow_id": exact_workflow_id,
            "inputs": [{
                "kind": "helper_file", "path": str(exact_sample_path),
                "sample_path": str(exact_sample_path), "helper_device_id": device["device_id"],
                "helper_file_id": file_id,
            }],
            "first_due": "2099-01-01T00:00:00+00:00",
            "interval_days": 1, "confirm": True,
            "helper_delivery_device_id": device["device_id"],
            "helper_delivery_folder_id": delivery_folder_id,
        },
    )
    assert exact_schedule.status_code == 200, exact_schedule.text
    exact_schedule_id = exact_schedule.json()["schedule"]["id"]
    assert exact_schedule.json()["schedule"]["local_helper"]["sources"][0]["kind"] == "file"
    assert exact_schedule.json()["schedule"]["local_helper"]["delivery_folder"]["id"] == delivery_folder_id

    exact_schedule_record = fb._read_record(fb.RECIPES_DIR / f"{exact_schedule_id}.json")
    delivery_name = "workflowrun_" + "1" * 32
    fb._queue_local_helper_delivery(
        exact_schedule_record, {"id": "account-a"}, "completed.csv",
        data=b"month,total\nJan,1\n", run_id=delivery_name,
    )
    fb._write_record(fb.RECIPES_DIR / f"{exact_schedule_id}.json", exact_schedule_record)
    deliveries = client.get(
        "/desktop/local-folder-helper/schedules", headers=helper_headers,
    ).json()["schedules"]
    listed_delivery_schedule = next(item for item in deliveries if item["id"] == exact_schedule_id)
    assert listed_delivery_schedule["deliveries"][0]["filename"] == "completed.csv"
    queued_delivery = exact_schedule_record["helper_delivery_queue"][0]
    fetched_delivery = client.get(
        f"/desktop/local-folder-helper/schedules/{exact_schedule_id}/deliveries/{queued_delivery['id']}",
        headers=helper_headers,
    )
    assert fetched_delivery.status_code == 200, fetched_delivery.text
    assert fetched_delivery.content == b"month,total\nJan,1\n"
    assert fetched_delivery.headers["x-falconbroom-sha256"] == queued_delivery["sha256"]
    acknowledged = client.post(
        f"/desktop/local-folder-helper/schedules/{exact_schedule_id}/deliveries/{queued_delivery['id']}/ack",
        headers=helper_headers,
    )
    assert acknowledged.status_code == 200, acknowledged.text
    assert fb._read_record(fb.RECIPES_DIR / f"{exact_schedule_id}.json")["helper_delivery_queue"] == []
    assert not desktop_vault.exists(Path(queued_delivery["path"]))

    file_schedule_id = f"workflowauto_{'d' * 32}"
    file_schedule = {
        "id": file_schedule_id,
        "type": "reusable_workflow_automatic_schedule",
        "owner": {"user_id": "account-a"},
        "workflow_id": f"workflow_{'e' * 32}",
        "workflow_name": "Exact file example",
        "workflow_version": 1,
        "inputs": [{"kind": "vault", "path": source_path, "sheet_name": None}],
        "local_helper": {
            "device_id": device["device_id"],
            "sources": [{"input_index": 0, "kind": "file", "file_id": file_id, "name": "monthly.csv"}],
        },
        "helper_queue": [],
        "helper_ledger": {},
        "state": "active",
        "next_due": "2099-01-01T00:00:00+00:00",
    }
    fb._write_record(fb.RECIPES_DIR / f"{file_schedule_id}.json", file_schedule)
    file_snapshot = {
        "key": "file", "fingerprint": "f" * 64,
        "input_paths": {"0": source_path}, "input_names": ["monthly.csv"],
    }
    queued_file = client.post(
        f"/desktop/local-folder-helper/schedules/{file_schedule_id}/snapshots",
        headers=helper_headers, json=file_snapshot,
    )
    assert queued_file.status_code == 200, queued_file.text
    removed_file = client.delete(
        f"/desktop/local-folder-helper/files/{file_id}", headers=helper_headers,
    )
    assert removed_file.status_code == 200, removed_file.text
    assert file_schedule_id in removed_file.json()["paused_schedules"]
    assert exact_schedule_id in removed_file.json()["paused_schedules"]
    paused_file_schedule = fb._read_record(fb.RECIPES_DIR / f"{file_schedule_id}.json")
    assert paused_file_schedule["state"] == "paused"
    paused_created_schedule = fb._read_record(fb.RECIPES_DIR / f"{exact_schedule_id}.json")
    assert paused_created_schedule["state"] == "paused"
    assert len(paused_file_schedule["helper_queue"]) == 1

    removed = client.delete(
        f"/desktop/local-folder-helper/folders/{folder_id}", headers=helper_headers,
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["paused_schedules"] == [schedule_id]
    paused_schedule = fb._read_record(fb.RECIPES_DIR / f"{schedule_id}.json")
    assert paused_schedule["state"] == "paused"
    assert len(paused_schedule["helper_queue"]) == 1
    assert client.get(
        "/desktop/local-folder-helper/schedules", headers=helper_headers,
    ).json()["schedules"][0]["state"] == "paused"
    assert client.get(
        "/desktop/local-folder-helper/schedules",
        headers={"Authorization": "Bearer fbh1.invalid"},
    ).status_code == 401
    assert client.post(
        f"/desktop/local-folder-helper/devices/{device['device_id']}/revoke",
        headers=headers_b,
    ).status_code == 404
    revoked = client.post(
        f"/desktop/local-folder-helper/devices/{device['device_id']}/revoke",
        headers=headers_a,
    )
    assert revoked.status_code == 200, revoked.text
    assert client.get("/desktop/local-folder-helper/schedules", headers=helper_headers).status_code == 404


def test_account_cleanup_queues_token_bound_helper_unpair_request(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for folder in ("uploads", "outputs", "recipes", "history", "inspections"):
        (Path("data") / folder).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(desktop_vault, "_root", None)
    monkeypatch.setattr(desktop_vault, "_master_key", None)
    monkeypatch.setattr(desktop_vault, "_cloud_mode", False)
    desktop_vault.initialize_cloud(Path("data"), _cloud_key())
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "0")
    user_id = "6a0d1258-0950-4bbb-a829-0d5718c47e9e"
    monkeypatch.setattr(fb, "_require_auth", lambda _request: {"id": user_id})
    client = TestClient(fb.app)
    paired = client.post(
        "/desktop/local-folder-helper/pair",
        headers={
            "Authorization": "Bearer signed-in-user",
            "X-FalconBroom-Expected-Account": user_id,
        },
        json={"device_name": "test computer"},
    )
    assert paired.status_code == 200, paired.text
    helper_headers = {"Authorization": f"Bearer {paired.json()['device_token']}"}

    fb._delete_local_user_data(user_id)

    pending = client.get("/desktop/local-folder-helper/deletion", headers=helper_headers)
    assert pending.status_code == 200, pending.text
    request_id = pending.json()["request_id"]
    assert pending.json()["required"] is True
    assert client.get(
        "/desktop/local-folder-helper/deletion",
        headers={"Authorization": "Bearer fbh1.invalid"},
    ).status_code == 401
    assert client.post(
        "/desktop/local-folder-helper/deletion/ack",
        headers=helper_headers,
        json={"request_id": "3b87c304-bef2-4c79-8ebd-bf26426467aa"},
    ).status_code == 404
    acknowledged = client.post(
        "/desktop/local-folder-helper/deletion/ack",
        headers=helper_headers,
        json={"request_id": request_id},
    )
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json() == {"acknowledged": True}
    assert not fb.account_deletion_gate.helper_cleanup_directory().joinpath(
        f"{paired.json()['device_id']}.json",
    ).exists()


def test_expired_helper_cleanup_requests_are_purged_without_helper_polling(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    request_dir = fb.account_deletion_gate.helper_cleanup_directory()
    expired_id = f"localhelper_{'a' * 32}"
    current_id = f"localhelper_{'b' * 32}"
    base = {
        "user_id": "6a0d1258-0950-4bbb-a829-0d5718c47e9e",
        "token_hash": "c" * 64,
    }
    (request_dir / f"{expired_id}.json").write_text(
        json.dumps({
            **base, "device_id": expired_id,
            "request_id": "3b87c304-bef2-4c79-8ebd-bf26426467aa",
            "expires_at": 99,
        }),
        encoding="utf-8",
    )
    (request_dir / f"{current_id}.json").write_text(
        json.dumps({
            **base, "device_id": current_id,
            "request_id": "4c98d415-cf35-4d8a-9fc0-c0375d378f3f",
            "expires_at": 101,
        }),
        encoding="utf-8",
    )

    assert fb._purge_expired_local_helper_cleanup_requests(now=100) == 1
    assert not (request_dir / f"{expired_id}.json").exists()
    assert (request_dir / f"{current_id}.json").is_file()
