import asyncio
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from fbroom import local_folder_helper
from fbroom import workflow_schedule_files, workflow_sqlite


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
