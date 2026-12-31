import base64
from pathlib import Path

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
    assert listed.json()["schedules"][0]["queued"] == 1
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
