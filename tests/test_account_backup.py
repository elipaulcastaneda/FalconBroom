import base64
import io
import json
from pathlib import Path

from fastapi.testclient import TestClient

from fbroom import account_backup, desktop_vault
from fbroom import main as fb


def _cloud_key():
    import secrets

    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def test_account_backup_is_passphrase_encrypted_account_scoped_and_merge_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    roots = {}
    for name in ("uploads", "outputs", "recipes", "history", "inspections"):
        roots[name] = Path("data") / name
        roots[name].mkdir(parents=True)
    monkeypatch.setattr(desktop_vault, "_root", None)
    monkeypatch.setattr(desktop_vault, "_master_key", None)
    monkeypatch.setattr(desktop_vault, "_cloud_mode", False)
    desktop_vault.initialize_cloud(Path("data"), _cloud_key())

    def store(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.plain")
        temporary.write_bytes(content)
        desktop_vault.seal_file(temporary, desktop_vault.encrypted_path(path))

    source = roots["uploads"] / "monthly.csv"
    store(source, b"month,total\nJan,1\n")
    store(
        source.with_name(source.name + ".meta.json"),
        json.dumps({"owner": {"user_id": "account-a"}}).encode(),
    )
    recipe = roots["recipes"] / "workflow.json"
    store(recipe, json.dumps({
        "id": "workflow_123", "owner": {"user_id": "account-a"},
        "name": "Monthly report",
    }).encode())
    nested_snapshot = roots["history"] / "snapshots" / "snapshot.csv"
    store(nested_snapshot, b"snapshot\n1\n")
    store(
        nested_snapshot.with_name(nested_snapshot.name + ".meta.json"),
        json.dumps({"owner": {"user_id": "account-a"}}).encode(),
    )
    store(
        roots["recipes"] / "helper-device.json",
        json.dumps({
            "type": "local_folder_helper_device", "owner": {"user_id": "account-a"},
            "token_hash": "must-not-be-exported",
        }).encode(),
    )
    mismatched = roots["recipes"] / "mismatched-owner.json"
    store(mismatched, json.dumps({"owner": {"user_id": "account-b"}}).encode())
    store(
        mismatched.with_name(mismatched.name + ".meta.json"),
        json.dumps({"owner": {"user_id": "account-a"}}).encode(),
    )
    foreign = roots["uploads"] / "other.csv"
    store(foreign, b"private\n")
    store(
        foreign.with_name(foreign.name + ".meta.json"),
        json.dumps({"owner": {"user_id": "account-b"}}).encode(),
    )

    temp_root = Path("data/temporary")
    backup_path = account_backup.create_backup(
        "account-a", roots, temp_root, "a long account backup passphrase",
    )
    backup_bytes = backup_path.read_bytes()
    assert backup_bytes.startswith(account_backup._MAGIC)
    assert b"must-not-be-exported" not in backup_bytes
    try:
        account_backup.restore_backup(
            "account-a", roots, temp_root, io.BytesIO(backup_bytes), "incorrect passphrase",
        )
    except account_backup.AccountBackupError as error:
        assert "incorrect" in str(error)
    else:
        raise AssertionError("A backup must not decrypt with an incorrect passphrase.")

    for path in (
        source, source.with_name(source.name + ".meta.json"), recipe,
        nested_snapshot, nested_snapshot.with_name(nested_snapshot.name + ".meta.json"),
    ):
        desktop_vault.delete(path)
    restored = account_backup.restore_backup(
        "account-a", roots, temp_root, io.BytesIO(backup_bytes),
        "a long account backup passphrase",
    )
    assert restored == {"imported": 5, "skipped_existing": 0}
    assert desktop_vault.read_bytes(source) == b"month,total\nJan,1\n"
    assert json.loads(desktop_vault.read_text(recipe))["owner"]["user_id"] == "account-a"
    assert desktop_vault.read_bytes(nested_snapshot) == b"snapshot\n1\n"

    merged = account_backup.restore_backup(
        "account-a", roots, temp_root, io.BytesIO(backup_bytes),
        "a long account backup passphrase",
    )
    assert merged == {"imported": 0, "skipped_existing": 5}
    try:
        account_backup.restore_backup(
            "account-b", roots, temp_root, io.BytesIO(backup_bytes),
            "a long account backup passphrase",
        )
    except account_backup.AccountBackupError as error:
        assert "signed-in account" in str(error)
    else:
        raise AssertionError("A backup must not be restorable into another account.")

    damaged = bytearray(backup_bytes)
    damaged[-1] ^= 1
    try:
        account_backup.restore_backup(
            "account-a", roots, temp_root, io.BytesIO(damaged),
            "a long account backup passphrase",
        )
    except account_backup.AccountBackupError as error:
        assert "incorrect" in str(error)
    else:
        raise AssertionError("A damaged backup must fail authentication.")


def test_account_backup_api_exports_and_restores_only_signed_in_account(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    roots = {}
    for name in ("uploads", "outputs", "recipes", "history", "inspections"):
        roots[name] = Path("data") / name
        roots[name].mkdir(parents=True)
    monkeypatch.setattr(desktop_vault, "_root", None)
    monkeypatch.setattr(desktop_vault, "_master_key", None)
    monkeypatch.setattr(desktop_vault, "_cloud_mode", False)
    desktop_vault.initialize_cloud(Path("data"), _cloud_key())
    monkeypatch.setattr(fb, "UPLOAD_DIR", roots["uploads"])
    monkeypatch.setattr(fb, "OUTPUTS_DIR", roots["outputs"])
    monkeypatch.setattr(fb, "RECIPES_DIR", roots["recipes"])
    monkeypatch.setattr(fb, "HISTORY_DIR", roots["history"])
    monkeypatch.setattr(fb, "INSPECTIONS_DIR", roots["inspections"])
    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "0")

    def authenticate(request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        return {"id": f"account-{token}"} if token in {"a", "b"} else None

    monkeypatch.setattr(fb, "_require_auth", authenticate)
    client = TestClient(fb.app)
    headers = {
        "Authorization": "Bearer a",
        "X-FalconBroom-Expected-Account": "account-a",
    }
    input_path = roots["uploads"] / "restore.csv"
    input_path.write_bytes(b"value\n42\n")
    fb._write_file_owner(input_path, {"id": "account-a"})

    exported = client.post(
        "/account/vault-backup/export", headers=headers,
        json={"passphrase": "a long account backup passphrase"},
    )
    assert exported.status_code == 200, exported.text
    assert exported.content.startswith(account_backup._MAGIC)
    desktop_vault.delete(input_path)
    desktop_vault.delete(input_path.with_name(input_path.name + ".meta.json"))
    restored = client.post(
        "/account/vault-backup/restore",
        headers=headers,
        data={"passphrase": "a long account backup passphrase"},
        files={"backup_file": ("backup.fbaccountbackup", exported.content, "application/octet-stream")},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json() == {"imported": 2, "skipped_existing": 0}
    assert desktop_vault.read_bytes(input_path) == b"value\n42\n"
