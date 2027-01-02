import asyncio
import hashlib
import os
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fbroom import local_folder_helper
from fbroom import workflow_schedule_files, workflow_sqlite


def _delivery_client(payload, response_hash):
    class DownloadResponse:
        is_success = True
        headers = {"X-FalconBroom-SHA256": response_hash}

        async def aiter_bytes(self, chunk_size):
            yield payload

    class StreamContext:
        async def __aenter__(self):
            return DownloadResponse()

        async def __aexit__(self, *_):
            return False

    class Client:
        stream_calls = 0
        acknowledgements = 0

        def stream(self, *_args, **_kwargs):
            self.stream_calls += 1
            return StreamContext()

        async def post(self, *_args, **_kwargs):
            self.acknowledgements += 1
            return type("Ack", (), {"is_success": True})()

    return Client()


def _delivery_fixture(folder, payload):
    digest = hashlib.sha256(payload).hexdigest()
    delivery_id = "d" * 32
    return (
        {
            "api_url": "https://api.example",
            "device_id": "device",
            "delivery_folders": [{"id": "f" * 32, "path": str(folder), "identity": {"id": "folder"}}],
        },
        {
            "id": "schedule",
            "deliveries": [{
                "id": delivery_id, "filename": "result.csv", "sha256": digest,
            }],
            "delivery_folder": {"id": "f" * 32},
        },
    )


def test_helper_local_delivery_verifies_download_and_acknowledges_matching_duplicate(tmp_path, monkeypatch):
    payload = b"name,value\nAlice,1\n"
    folder = tmp_path / "destination"
    folder.mkdir()
    config_path = tmp_path / "helper" / "settings.json"
    monkeypatch.setattr(local_folder_helper, "_CONFIG_PATH", config_path)
    monkeypatch.setattr(
        local_folder_helper, "_validated_folder",
        lambda path, identity: (Path(path), identity),
    )
    monkeypatch.setattr(local_folder_helper, "_headers", lambda _config: {})

    def publish_file(folder_path, filename, temporary, _identity, _temporary_name):
        with (Path(folder_path) / filename).open("xb") as output:
            output.write(Path(temporary).read_bytes())

    monkeypatch.setattr(local_folder_helper.workflow_delivery_windows, "publish_file", publish_file)
    config, schedule = _delivery_fixture(folder, payload)
    client = _delivery_client(payload, hashlib.sha256(payload).hexdigest())

    asyncio.run(local_folder_helper._process_local_deliveries(client, config, schedule))
    assert (folder / "result.csv").read_bytes() == payload
    assert client.stream_calls == 1
    assert client.acknowledgements == 1
    assert not list(config_path.parent.glob(".delivery-*.tmp"))

    asyncio.run(local_folder_helper._process_local_deliveries(client, config, schedule))
    assert client.stream_calls == 1
    assert client.acknowledgements == 2


def test_helper_local_delivery_rejects_checksum_mismatch_and_conflicting_file(tmp_path, monkeypatch):
    payload = b"name,value\nAlice,1\n"
    folder = tmp_path / "destination"
    folder.mkdir()
    config_path = tmp_path / "helper" / "settings.json"
    monkeypatch.setattr(local_folder_helper, "_CONFIG_PATH", config_path)
    monkeypatch.setattr(
        local_folder_helper, "_validated_folder",
        lambda path, identity: (Path(path), identity),
    )
    monkeypatch.setattr(local_folder_helper, "_headers", lambda _config: {})
    config, schedule = _delivery_fixture(folder, payload)

    with pytest.raises(RuntimeError, match="checksum did not match"):
        asyncio.run(local_folder_helper._process_local_deliveries(
            _delivery_client(payload, "0" * 64), config, schedule,
        ))
    assert not (folder / "result.csv").exists()
    assert not list(config_path.parent.glob(".delivery-*.tmp"))

    (folder / "result.csv").write_bytes(b"existing file")
    client = _delivery_client(payload, hashlib.sha256(payload).hexdigest())
    with pytest.raises(RuntimeError, match="already exists with different contents"):
        asyncio.run(local_folder_helper._process_local_deliveries(client, config, schedule))
    assert client.acknowledgements == 0
    assert (folder / "result.csv").read_bytes() == b"existing file"


@pytest.mark.skipif(os.name != "nt", reason="The local helper only scans Windows paths")
def test_folder_scan_reads_supported_top_level_files_only(tmp_path):
    folder = tmp_path / "monitored"
    nested = folder / "nested"
    nested.mkdir(parents=True)
    source = folder / "monthly.csv"
    source.write_bytes(b"month,total\nJan,1\n")
    (folder / "notes.txt").write_text("not an input", encoding="utf-8")
    (nested / "monthly.csv").write_bytes(b"nested data")

    entries = local_folder_helper._folder_entries(folder)

    assert list(entries) == ["monthly"]
    assert local_folder_helper.read_local_input(str(source)) == b"month,total\nJan,1\n"


@pytest.mark.skipif(os.name != "nt", reason="The local helper only scans Windows paths")
def test_large_folder_scan_does_not_apply_a_fixed_byte_ceiling(tmp_path):
    folder = tmp_path / "large"
    folder.mkdir()
    source = folder / "large.csv"
    with source.open("wb") as file:
        file.truncate(101 * 1024 * 1024)

    entries = local_folder_helper._folder_entries(folder, allow_large_csv=True)

    assert entries["large"][1].st_size == 101 * 1024 * 1024


def test_large_helper_upload_streams_file_chunks_and_checks_fingerprint(tmp_path):
    source = tmp_path / "large.csv"
    source.write_bytes(b"col\n" + b"x\n" * (1024 * 1024))
    fingerprint = local_folder_helper._large_file_fingerprint(source, source.name)

    async def collect():
        return [chunk async for chunk in local_folder_helper._file_chunks(source, fingerprint)]

    chunks = asyncio.run(collect())

    assert b"".join(chunks) == source.read_bytes()
    assert all(0 < len(chunk) <= 1024 * 1024 for chunk in chunks)
    source.write_bytes(b"changed\n")

    async def collect_changed():
        return [chunk async for chunk in local_folder_helper._file_chunks(source, fingerprint)]

    with pytest.raises(RuntimeError, match="changed while it was being uploaded"):
        asyncio.run(collect_changed())


@pytest.mark.skipif(os.name != "nt", reason="The local helper only reads Windows paths")
def test_sqlite_snapshot_exports_selected_table_and_rejects_blobs(tmp_path):
    database = tmp_path / "reports.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE report (name TEXT, amount INTEGER, note TEXT)")
        connection.executemany(
            "INSERT INTO report VALUES (?, ?, ?)",
            [("Alice", 12, None), ("Bob", 7, "paid")],
        )
        connection.execute("CREATE TABLE hidden (value TEXT)")
        connection.execute("INSERT INTO hidden VALUES ('not selected')")

    snapshot = workflow_sqlite.snapshot(str(database), "report")

    assert snapshot == b"name,amount,note\nAlice,12,\nBob,7,paid\n"
    with sqlite3.connect(database) as connection:
        connection.execute("INSERT INTO report VALUES ('Carol', 3, 'later')")
    assert workflow_sqlite.snapshot(str(database), "report") == (
        b"name,amount,note\nAlice,12,\nBob,7,paid\nCarol,3,later\n"
    )

    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE binary_data (value BLOB)")
        connection.execute("INSERT INTO binary_data VALUES (?)", (sqlite3.Binary(b"secret"),))
    with pytest.raises(workflow_schedule_files.ScheduleFileError, match="BLOBs"):
        workflow_sqlite.snapshot(str(database), "binary_data")


@pytest.mark.skipif(os.name != "nt", reason="The local helper only reads Windows paths")
def test_sqlite_change_is_snapshotted_and_queued_for_its_schedule(tmp_path, monkeypatch):
    database = tmp_path / "monitored.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE report (name TEXT, amount INTEGER)")
        connection.execute("INSERT INTO report VALUES ('Alice', 12)")

    schedule_id = f"workflowauto_{'a' * 32}"
    database_id = "b" * 32
    work_key = f"{schedule_id}:sqlite-tables"
    config = {
        "device_id": "test-device",
        "api_url": "https://falconbroom.example",
        "sqlite_databases": [{
            "id": database_id, "name": database.name, "path": str(database),
            "identity": local_folder_helper._sqlite_identity(database),
        }],
        "seen": {},
        "stability": {},
        "pending": {},
    }
    schedule = {
        "id": schedule_id,
        "state": "active",
        "sources": [{
            "input_index": 0, "kind": "sqlite",
            "database_id": database_id, "table_name": "report",
        }],
    }
    uploaded = []
    queued = []

    async def upload_snapshot(client, current_config, filename, data, allow_large_csv=False):
        uploaded.append((filename, data, allow_large_csv))
        return "/account/uploads/monitored_report.csv"

    class Response:
        status_code = 200
        is_success = True

    class Client:
        async def post(self, url, *, headers, json):
            queued.append((url, headers, json))
            return Response()

    monkeypatch.setattr(local_folder_helper, "_headers", lambda current_config: {"Authorization": "Bearer test"})
    monkeypatch.setattr(local_folder_helper, "_upload_snapshot_data", upload_snapshot)
    monkeypatch.setattr(local_folder_helper, "_write_config", lambda current_config: None)

    asyncio.run(local_folder_helper._process_sqlite_schedule(Client(), config, schedule))
    assert not uploaded
    config["stability"][work_key]["first_seen"] = 0
    asyncio.run(local_folder_helper._process_sqlite_schedule(Client(), config, schedule))

    assert uploaded == [("monitored_report.csv", b"name,amount\nAlice,12\n", False)]
    assert queued[0][0] == (
        f"https://falconbroom.example/desktop/local-folder-helper/schedules/{schedule_id}/snapshots"
    )
    assert queued[0][2]["input_paths"] == {"0": "/account/uploads/monitored_report.csv"}
    assert queued[0][2]["input_names"] == ["monitored_report.csv"]
    assert work_key in config["seen"]
    assert work_key not in config["pending"]
    assert work_key not in config["stability"]


def test_exact_file_change_is_stabilized_uploaded_and_queued(tmp_path, monkeypatch):
    source = tmp_path / "monthly.csv"
    second_source = tmp_path / "prices.json"
    source.write_bytes(b"month,total\nJan,1\n")
    second_source.write_text('{"price": 1}', encoding="utf-8")
    identity = {"device": str(source.stat().st_dev), "file_id": str(source.stat().st_ino)}
    second_identity = {
        "device": str(second_source.stat().st_dev), "file_id": str(second_source.stat().st_ino),
    }
    schedule_id = f"workflowauto_{'c' * 32}"
    work_key = f"{schedule_id}:files"
    config = {
        "device_id": "test-device", "api_url": "https://falconbroom.example",
        "files": [{
            "id": "d" * 32, "name": source.name, "path": str(source), "identity": identity,
        }, {
            "id": "e" * 32, "name": second_source.name, "path": str(second_source),
            "identity": second_identity,
        }],
        "seen": {}, "stability": {}, "pending": {},
    }
    schedule = {
        "id": schedule_id, "state": "active", "large_csv_inputs": False,
        "sources": [
            {"input_index": 0, "kind": "file", "file_id": "d" * 32},
            {"input_index": 1, "kind": "file", "file_id": "e" * 32},
        ],
    }
    uploaded = []
    queued = []

    async def upload_snapshot(client, current_config, path, **kwargs):
        uploaded.append((path.name, kwargs))
        return f"/account/uploads/{path.name}"

    class Response:
        status_code = 200
        is_success = True

    class Client:
        async def post(self, url, *, headers, json):
            queued.append((url, json))
            return Response()

    paths = {str(source): (source, identity), str(second_source): (second_source, second_identity)}
    monkeypatch.setattr(local_folder_helper, "_validated_file", lambda path, expected: paths[path])
    monkeypatch.setattr(
        local_folder_helper, "_file_identity",
        lambda path: identity if path == source else second_identity,
    )
    monkeypatch.setattr(local_folder_helper, "_headers", lambda current_config: {"Authorization": "Bearer test"})
    monkeypatch.setattr(local_folder_helper, "_upload_snapshot", upload_snapshot)
    monkeypatch.setattr(local_folder_helper, "_write_config", lambda current_config: None)

    client = Client()
    asyncio.run(local_folder_helper._process_file_schedule(client, config, schedule))
    assert not uploaded
    config["stability"][work_key]["first_seen"] = 0
    asyncio.run(local_folder_helper._process_file_schedule(client, config, schedule))

    assert uploaded == [
        ("monthly.csv", {"allow_large_csv": False, "expected_hash": None}),
        ("prices.json", {"allow_large_csv": False, "expected_hash": None}),
    ]
    assert queued[0][0].endswith(f"/schedules/{schedule_id}/snapshots")
    assert queued[0][1]["input_paths"] == {
        "0": "/account/uploads/monthly.csv", "1": "/account/uploads/prices.json",
    }
    assert queued[0][1]["input_names"] == ["monthly.csv", "prices.json"]
    assert work_key in config["seen"]
    assert work_key not in config["pending"]
    assert work_key not in config["stability"]


def test_loopback_service_enforces_host_and_origin_and_allows_preflight(tmp_path, monkeypatch):
    monkeypatch.setattr(local_folder_helper, "_CONFIG_PATH", tmp_path / "settings.json")
    trusted_origin = "https://falconbroom.com"
    with TestClient(local_folder_helper.app, client=("127.0.0.1", 49152)) as client:
        trusted = client.get(
            "/v1/status",
            headers={"Host": "127.0.0.1:47652", "Origin": trusted_origin},
        )
        assert trusted.status_code == 200
        assert trusted.headers["access-control-allow-origin"] == trusted_origin

        untrusted = client.get(
            "/v1/status",
            headers={"Host": "127.0.0.1:47652", "Origin": "https://attacker.example"},
        )
        assert untrusted.status_code == 403

        development_origin = client.get(
            "/v1/status",
            headers={"Host": "127.0.0.1:47652", "Origin": "http://localhost:1421"},
        )
        assert development_origin.status_code == 403

        wrong_host = client.get(
            "/v1/status",
            headers={"Host": "attacker.example", "Origin": trusted_origin},
        )
        assert wrong_host.status_code == 403

        preflight = client.options(
            "/v1/folders",
            headers={
                "Host": "127.0.0.1:47652",
                "Origin": trusted_origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type,x-falconbroom-local-helper",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == trusted_origin


def test_online_helper_unpairs_after_receiving_account_deletion_request(monkeypatch):
    device_id = "localhelper_" + "a" * 32
    credential = f"fbh1.{device_id}." + "b" * 43
    request_id = "6a0d1258-0950-4bbb-a829-0d5718c47e9e"
    config = {
        "api_url": "https://api.example",
        "device_id": device_id,
        "pending": {"old": {"schedule_id": "schedule"}},
        "seen": {"old": "hash"},
    }
    calls = []

    class Response:
        status_code = 200
        is_success = True

        def json(self):
            return {"required": True, "request_id": request_id}

    class Client:
        async def get(self, url, headers):
            calls.append(["get", url, headers])
            return Response()

        async def post(self, url, headers, json):
            calls.append(["post", url, headers, json])
            return Response()

    monkeypatch.setattr(local_folder_helper, "_credential", lambda _device_id: credential)
    monkeypatch.setattr(local_folder_helper, "_clear_local_pairing", lambda value: value.clear())

    assert asyncio.run(local_folder_helper._consume_account_deletion_request(Client(), config))
    assert config == {}
    assert calls == [
        [
            "get",
            "https://api.example/desktop/local-folder-helper/deletion",
            {"Authorization": f"Bearer {credential}"},
        ],
        [
            "post",
            "https://api.example/desktop/local-folder-helper/deletion/ack",
            {"Authorization": f"Bearer {credential}"},
            {"request_id": request_id},
        ],
    ]
