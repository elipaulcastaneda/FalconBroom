import os

import pytest
from fastapi.testclient import TestClient

from fbroom import local_folder_helper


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
