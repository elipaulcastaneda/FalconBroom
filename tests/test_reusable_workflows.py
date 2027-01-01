import json
import os
import io
import base64
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import jwt
import pytest
import pyzipper
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from fbroom import desktop_vault, main
from fbroom.desktop_workspace import account_workspace
from fbroom.step_catalog import parse_instruction


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Desktop vault requires Windows DPAPI")


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("uploads", "outputs", "recipes", "history", "inspections"):
        (Path("data") / name).mkdir(parents=True)
    monkeypatch.setattr(desktop_vault, "_root", None)
    monkeypatch.setattr(desktop_vault, "_master_key", None)
    monkeypatch.setenv("FALCONBROOM_LOCAL_MODE", "1")
    monkeypatch.setenv("FALCONBROOM_DESKTOP_SECRET", "a" * 64)
    monkeypatch.setenv("FALCONBROOM_DESKTOP_ACCOUNT_ISOLATION", "1")
    monkeypatch.setenv("FALCONBROOM_DESKTOP_ACCOUNT_URL", "https://project.supabase.co")
    monkeypatch.setenv("FALCONBROOM_REMOTE_POLICY_FILE", str(tmp_path / "data" / "remote-services.json"))
    desktop_vault.initialize(Path("data"))
    users = {
        "a": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "b": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    }

    async def verify(client, project, public_key, authorization):
        key = authorization.removeprefix("Bearer ")
        if key not in users:
            raise HTTPException(status_code=401, detail="Invalid account")
        return {"id": users[key]}

    monkeypatch.setattr(main, "verify_desktop_account", verify)
    client = TestClient(main.app)

    def headers(account):
        return {
            "X-FalconBroom-Desktop-Token": "a" * 64,
            "X-FalconBroom-Account-Publishable-Key": "public",
            "X-FalconBroom-Expected-Account": users[account],
            "Authorization": f"Bearer {account}",
        }

    def upload(account, name, content):
        user = {"id": users[account]}
        with account_workspace("https://project.supabase.co", user["id"]):
            source = main.UPLOAD_DIR / name
            normalized = main.UPLOAD_DIR / f"{name}.normalized.csv"
            metadata = normalized.with_suffix(".json")
            desktop_vault.write_encrypted_bytes(source, content)
            desktop_vault.write_encrypted_bytes(normalized, b"placeholder\nvalue\n")
            desktop_vault.write_encrypted_bytes(
                metadata,
                json.dumps({"source_path": str(source), "source_kind": "csv"}).encode(),
            )
            for path in (source, normalized, metadata):
                main._write_file_owner(path, user)
            return str(source), str(normalized)

    return client, headers, upload


def create_workflow(client, headers, source):
    response = client.post(
        "/desktop/reusable-workflows",
        headers=headers,
        json={
            "name": "Clean customers",
            "source_path": source,
            "steps": [
                {"action": "normalize", "column": "name", "params": {"case": "lower"}},
                {"action": "deduplicate", "column": None, "params": {}},
            ],
        },
    )
    if response.status_code == 200:
        workflow_id = response.json()["workflow"]["id"]
        approval = client.post(
            f"/desktop/reusable-workflows/{workflow_id}/approve",
            headers=headers,
            json={"confirm": True},
        )
        assert approval.status_code == 200, approval.text
    return response


def test_blank_workflow_requires_approval_and_supports_later_operations(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\nBob,002\n")
    payload = {"name": "Blank", "source_path": normalized, "steps": []}
    assert client.post("/desktop/reusable-workflows", headers=headers("b"), json=payload).status_code == 404
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json=payload)
    assert saved.status_code == 200, saved.text
    workflow = saved.json()["workflow"]
    assert workflow["status"] == "draft" and workflow["steps"] == []
    assert workflow["expected_columns"] == ["name", "id"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code != 200
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": False}).status_code == 400
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    missing, _ = upload("a", "missing.csv", b"name\nAlice\n")
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": missing}).status_code == 400
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [[" Alice ", "001"], ["Bob", "002"]]
    token = review.json()["review_token"]
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": False}).status_code == 400
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True})
    assert run.status_code == 200, run.text
    assert desktop_vault.read_bytes(Path(run.json()["run"]["output_path"])) == b"name,id\n Alice ,001\nBob,002\n"

    quality = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "unique", "column": "id", "severity": "block"}],
    })
    assert quality.status_code == 200, quality.text
    quality_endpoint = f"/desktop/reusable-workflows/{quality.json()['workflow']['id']}"
    assert client.post(f"{quality_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    duplicate, _ = upload("a", "duplicate.csv", b"name,id\nAlice,001\nBob,001\n")
    quality_review = client.post(f"{quality_endpoint}/review", headers=headers("a"), json={"source_path": duplicate})
    assert quality_review.status_code == 200 and quality_review.json()["quality_blocked"]
    blocked = client.post(f"{quality_endpoint}/run", headers=headers("a"), json={
        "review_token": quality_review.json()["review_token"], "confirm": True,
    })
    assert blocked.status_code == 422

    transformed = client.post(f"{endpoint}/save-transform-version", headers=headers("a"), json={
        "step": {"action": "normalize", "column": "name", "params": {"case": "lower"}},
    })
    assert transformed.status_code == 200, transformed.text
    transformed_endpoint = f"/desktop/reusable-workflows/{transformed.json()['workflow']['id']}"
    assert client.post(f"{transformed_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    transformed_review = client.post(f"{transformed_endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert transformed_review.status_code == 200 and transformed_review.json()["after"][0] == ["alice", "001"]

    graph = {"nodes": [], "outputs": [{"name": "all", "node": "main", "rules": []}]}
    branch = client.post(f"{endpoint}/save-branch-version", headers=headers("a"), json={"graph": graph})
    assert branch.status_code == 200, branch.text
    branch_endpoint = f"/desktop/reusable-workflows/{branch.json()['workflow']['id']}"
    assert client.post(f"{branch_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    branch_review = client.post(f"{branch_endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert branch_review.status_code == 200, branch_review.text
    assert branch_review.json()["output_manifest"][0]["rows"] == 2
    branch_run = client.post(f"{branch_endpoint}/run", headers=headers("a"), json={
        "review_token": branch_review.json()["review_token"], "confirm": True,
    })
    assert branch_run.status_code == 200, branch_run.text
    branch_url = f"/desktop/reusable-workflows/history/{branch_run.json()['run']['id']}/outputs/all"
    assert client.get(branch_url, headers=headers("a")).content == b"name,id\n Alice ,001\nBob,002\n"

    right, _ = upload("a", "right.csv", b"id,region\n001,West\n")
    join = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    joined = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=join)
    assert joined.status_code == 200, joined.text
    joined_endpoint = f"/desktop/reusable-workflows/{joined.json()['workflow']['id']}"
    assert client.post(f"{joined_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    joined_review = client.post(f"{joined_endpoint}/review", headers=headers("a"), json={"source_path": source, "join": join})
    assert joined_review.status_code == 200, joined_review.text
    assert joined_review.json()["after"][0] == [" Alice ", "001", "001", "West"]

    schedule_endpoint = "/desktop/reusable-workflows/automatic-schedules"
    schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert schedule.status_code == 200, schedule.text
    _make_automatic_schedule_due(schedule.json()["schedule"])
    tick = client.post(f"{schedule_endpoint}/tick", headers=headers("a"))
    assert tick.status_code == 200, tick.text
    assert tick.json()["schedule"]["last_result"]["status"] == "completed"


def test_blank_workbook_workflow_preserves_formula_and_sheet_selection(desktop):
    client, headers, upload = desktop
    book = Workbook()
    book.active.title = "Main"
    book.active.append(["name", "amount"])
    book.active.append(["Alice", "=1+2"])
    book.create_sheet("Other").append(["extra"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    excel_workbook = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as original, zipfile.ZipFile(excel_workbook, "w") as modified:
        for item in original.infolist():
            contents = original.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                before = b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                assert before in contents
                contents = contents.replace(
                    before,
                    b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                    b' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
                    b' xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac"'
                    b' xmlns:xr="http://schemas.microsoft.com/office/spreadsheetml/2014/revision"'
                    b' mc:Ignorable="x14ac xr" xr:uid="{7E49C11F-2685-4C13-839A-7C2BFD374CE1}">',
                    1,
                )
                contents = contents.replace(b'<row r="2"', b'<row x14ac:dyDescent="0.35" r="2"', 1)
            modified.writestr(item, contents)
    source, normalized = upload("a", "book.xlsx", excel_workbook.getvalue())
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.write_encrypted_bytes(Path(normalized).with_suffix(".json"), json.dumps({
            "source_path": source, "source_kind": "xlsx",
        }).encode())
    payload = {"name": "Blank workbook", "source_path": normalized, "steps": []}
    assert client.post("/desktop/reusable-workflows", headers=headers("a"), json=payload).status_code == 400
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={**payload, "sheet_name": "Main"})
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Main"})
    assert review.status_code == 200, review.text
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert run.status_code == 200, run.text
    output = load_workbook(io.BytesIO(desktop_vault.read_bytes(Path(run.json()["run"]["output_path"]))))
    assert output["Main"]["B2"].value == "=1+2" and output.sheetnames == ["Main", "Other"]
    output.close()


def test_source_literal_replacement_recipe_can_be_saved_reviewed_and_run(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nA.A.A,001\na.a,002\nplain,003\n")
    steps = parse_instruction('replace "." with "$1" in name', ["name", "id"])
    assert steps == [{"action": "replace", "column": "name", "params": {"old": ".", "new": "$1"}}]
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Replace text", "source_path": normalized, "steps": steps,
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["workflow"]["status"] == "draft"
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code == 403
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["A$1A.A", "001"], ["a$1a", "002"], ["plain", "003"]]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    assert desktop_vault.read_bytes(Path(run.json()["run"]["output_path"])) == (
        b"name,id\nA$1A.A,001\na$1a,002\nplain,003\n"
    )
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["A.A", "001"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    workbook, _ = upload("a", "book.xlsx", stream.getvalue())
    rejected = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": workbook})
    assert rejected.status_code == 400
    assert "unsupported action" in rejected.text
def test_source_actions_require_approval_review_and_run_in_vault(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "actions.csv", b"id,amount,status\nA-1,10,new\nA-2,,old\nA-3,20,new\n")
    steps = [
        {"action": "regex_replace", "column": "id", "params": {"pattern": "^A-", "replace": ""}},
        {"action": "map", "column": "status", "params": {"mapping": {"new": "open"}}},
        {"action": "impute", "column": "amount", "params": {"strategy": "mean"}},
        {"action": "cast", "column": "amount", "params": {"to": "int"}},
        {"action": "conditional", "column": "status", "params": {
            "value": "review", "condition": {"column": "amount", "op": ">=", "value": 15}}},
    ]
    payload = {"name": "Source actions", "source_path": normalized, "steps": steps}
    assert client.post("/desktop/reusable-workflows", headers=headers("b"), json=payload).status_code == 404
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json=payload)
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code == 403
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["1", "10", "open"], ["2", "15", "review"], ["3", "20", "review"]]
    token = review.json()["review_token"]
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": False}).status_code == 400
    executed = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True})
    assert executed.status_code == 200, executed.text
    assert desktop_vault.read_bytes(Path(executed.json()["run"]["output_path"])) == (
        b"id,amount,status\n1,10,open\n2,15,review\n3,20,review\n"
    )
    invalid, _ = upload("a", "invalid.csv", b"id,amount,status\nA-1,invalid,new\n")
    failed = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": invalid})
    assert failed.status_code == 400
    assert "invalid" not in failed.text.lower()

    book = Workbook()
    book.active.append(["id", "amount", "status"])
    book.active.append(["A-1", "10", "new"])
    data = io.BytesIO()
    book.save(data)
    book.close()
    workbook, _ = upload("a", "actions.xlsx", data.getvalue())
    workbook_review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": workbook})
    assert workbook_review.status_code == 200, workbook_review.text
    assert workbook_review.json()["after"] == [["1", 10, "open"]]
    workbook_run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": workbook_review.json()["review_token"], "confirm": True,
    })
    assert workbook_run.status_code == 200, workbook_run.text
    result = load_workbook(io.BytesIO(desktop_vault.read_bytes(Path(workbook_run.json()["run"]["output_path"]))))
    assert [cell.value for cell in result.active[2]] == ["1", 10, "open"]
    result.close()
    right, _ = upload("a", "action-join.csv", b"id,region\n1,West\n")
    join = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    joined = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=join)
    assert joined.status_code == 200, joined.text
    joined_endpoint = f"/desktop/reusable-workflows/{joined.json()['workflow']['id']}"
    assert client.post(f"{joined_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    joined_review = client.post(f"{joined_endpoint}/review", headers=headers("a"), json={"source_path": source, "join": join})
    assert joined_review.status_code == 200, joined_review.text
    assert joined_review.json()["after"][0] == ["1", "10", "open", "1", "West"]
    graph = {"nodes": [{"id": "mapped", "type": "transform", "input": "main", "step": {
        "action": "map", "column": "status", "params": {"mapping": {"open": "ready"}},
    }}], "outputs": [{"name": "mapped", "node": "mapped", "rules": []}]}
    branch = client.post(f"{endpoint}/save-branch-version", headers=headers("a"), json={"graph": graph})
    assert branch.status_code == 200, branch.text
    branch_endpoint = f"/desktop/reusable-workflows/{branch.json()['workflow']['id']}"
    assert client.post(f"{branch_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    branch_review = client.post(f"{branch_endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert branch_review.status_code == 200, branch_review.text
    branch_run = client.post(f"{branch_endpoint}/run", headers=headers("a"), json={
        "review_token": branch_review.json()["review_token"], "confirm": True,
    })
    assert branch_run.status_code == 200, branch_run.text
    url = f"/desktop/reusable-workflows/history/{branch_run.json()['run']['id']}/outputs/mapped"
    assert client.get(url, headers=headers("a")).content == b"id,amount,status\n1,10,ready\n2,15,review\n3,20,review\n"
    schedule_endpoint = "/desktop/reusable-workflows/automatic-schedules"
    schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": saved.json()["workflow"]["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert schedule.status_code == 200, schedule.text
    _make_automatic_schedule_due(schedule.json()["schedule"])
    tick = client.post(f"{schedule_endpoint}/tick", headers=headers("a"))
    assert tick.status_code == 200, tick.text
    assert tick.json()["schedule"]["last_result"]["status"] == "completed"


def test_source_generated_conditional_can_be_saved_and_reviewed(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "conditional.csv", b"amount,status\n11,new\n5,new\n")
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.write_encrypted_bytes(Path(normalized), b"amount,status\n11,new\n5,new\n")
    generated = client.post("/recipe-from-text", headers=headers("a"), json={
        "source_path": normalized, "instruction": "if amount > 10 then set status to review",
    })
    assert generated.status_code == 200, generated.text
    steps = generated.json()["recipe"]["cleaning_steps"]
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Conditional", "source_path": normalized, "steps": steps,
    })
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["11", "review"], ["5", "new"]]


def test_xlsx_workflow_creates_reviews_runs_and_schedules_native_actions(desktop):
    client, headers, upload = desktop
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["amount", "date", "note", "formula"])
    sheet.append(["2", "2025-01-02", "new", "=1+1"])
    sheet.append([None, "2025-01-03", "old", "=2+2"])
    sheet.append(["4", "2025-01-04", "new", "=3+3"])
    sheet["A3"].font = Font(bold=True)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, normalized = upload("a", "workflow.xlsx", stream.getvalue())
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.write_encrypted_bytes(Path(normalized).with_suffix(".json"),
                                            json.dumps({"source_path": source, "source_kind": "xlsx"}).encode())
    steps = [
        {"action": "impute", "column": "amount", "params": {"strategy": "mean"}},
        {"action": "cast", "column": "amount", "params": {"to": "int"}},
        {"action": "cast", "column": "date", "params": {"to": "date", "fmt": "%Y-%m-%d"}},
        {"action": "map", "column": "note", "params": {"mapping": {"new": "open"}}},
    ]
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook actions", "source_path": normalized, "sheet_name": "Data", "steps": steps,
    })
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Data"}).status_code == 403
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Data"})
    assert review.status_code == 200, review.text
    assert review.json()["after"][1][0] == 3
    result = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert result.status_code == 200, result.text
    output = load_workbook(io.BytesIO(desktop_vault.read_bytes(Path(result.json()["run"]["output_path"]))))
    assert output["Data"]["A3"].value == 3 and output["Data"]["A3"].font.bold
    assert output["Data"]["B2"].value.isoformat() == "2025-01-02"
    assert output["Data"]["D2"].value == "=1+1"
    output.close()
    join_book = Workbook()
    join_book.active.title = "Data"
    join_book.active.append(["amount", "date", "note", "formula"])
    join_book.active.append(["2", "2025-01-02", "new", "ordinary"])
    join_book.active.append([None, "2025-01-03", "old", "ordinary"])
    join_book.active.append(["4", "2025-01-04", "new", "ordinary"])
    join_data = io.BytesIO()
    join_book.save(join_data)
    join_book.close()
    join_input, _ = upload("a", "join-workbook.xlsx", join_data.getvalue())
    right, _ = upload("a", "join-amount.csv", b"amount,region\n3,West\n")
    join = {"source_path": right, "left_key": "amount", "right_key": "amount", "join_type": "left"}
    joined = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=join)
    assert joined.status_code == 200, joined.text
    joined_endpoint = f"/desktop/reusable-workflows/{joined.json()['workflow']['id']}"
    assert client.post(f"{joined_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    joined_review = client.post(f"{joined_endpoint}/review", headers=headers("a"), json={
        "source_path": join_input, "sheet_name": "Data", "join": join,
    })
    assert joined_review.status_code == 200, joined_review.text
    assert joined_review.json()["after"][1][-2:] == ["3", "West"]
    schedule_endpoint = "/desktop/reusable-workflows/automatic-schedules"
    schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": saved.json()["workflow"]["id"],
        "inputs": [{"kind": "vault", "path": source, "sheet_name": "Data"}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert schedule.status_code == 200, schedule.text
    _make_automatic_schedule_due(schedule.json()["schedule"])
    tick = client.post(f"{schedule_endpoint}/tick", headers=headers("a"))
    assert tick.status_code == 200, tick.text
    assert tick.json()["schedule"]["last_result"]["status"] == "completed"


def test_source_generated_mean_recipe_uses_mean_in_workflow(desktop):
    client, headers, upload = desktop
    content = b"amount,id\n2,a\n4,b\n12,c\n,d\n"
    source, normalized = upload("a", "mean.csv", content)
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.write_encrypted_bytes(Path(normalized), content)
    generated = client.post("/recipe-from-text", headers=headers("a"), json={
        "source_path": normalized, "instruction": "fill missing values in amount using mean",
    })
    assert generated.status_code == 200, generated.text
    steps = generated.json()["recipe"]["cleaning_steps"]
    assert steps == [{"action": "impute", "column": "amount", "params": {"strategy": "mean"}}]
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Mean", "source_path": normalized, "steps": steps,
    })
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["2", "a"], ["4", "b"], ["12", "c"], ["6", "d"]]


def test_review_and_run_are_owned_encrypted_and_single_use(desktop):
    client, headers, upload = desktop
    _, original_normalized = upload("a", "original.csv", b"name,id\n Alice ,001\n")
    new_source, _ = upload("a", "new.csv", b"name,id\n BOB ,002\nbob,002\n")
    saved = create_workflow(client, headers("a"), original_normalized)
    assert saved.status_code == 200, saved.text
    workflow = saved.json()["workflow"]
    workflow_id = workflow["id"]
    assert client.get("/recipes", headers=headers("a")).json()["recipes"] == []
    assert client.get(f"/recipes/{workflow_id}", headers=headers("a")).status_code == 404
    assert client.get("/desktop/reusable-workflows", headers=headers("b")).json()["workflows"] == []

    endpoint = f"/desktop/reusable-workflows/{workflow_id}"
    denied = client.post(f"{endpoint}/review", headers=headers("b"), json={"source_path": new_source})
    assert denied.status_code == 404
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": new_source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["bob", "002"]]
    token = review.json()["review_token"]
    not_confirmed = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": False})
    assert not_confirmed.status_code == 400
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True})
    assert run.status_code == 200, run.text
    result = run.json()["run"]
    assert result["status"] == "completed"
    output = Path(result["output_path"])
    assert not output.exists()
    assert desktop_vault.encrypted_path(output).exists()
    assert desktop_vault.read_bytes(output) == b"name,id\nbob,002\n"
    assert desktop_vault.read_bytes(Path(new_source)) == b"name,id\n BOB ,002\nbob,002\n"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        history_file = main.HISTORY_DIR / f"{result['id']}.json"
        assert not history_file.exists()
        assert desktop_vault.encrypted_path(history_file).exists()
        assert b"BOB" not in desktop_vault.read_bytes(history_file)
    downloaded = client.get("/download", headers=headers("a"), params={"path": str(output)})
    assert downloaded.status_code == 200
    assert downloaded.content == b"name,id\nbob,002\n"
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True}).status_code == 409
    assert len(client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]) == 1
    assert client.get("/desktop/reusable-workflows/history", headers=headers("b")).json()["history"] == []
    assert client.get("/download", headers=headers("b"), params={"path": str(output)}).status_code == 404


@pytest.mark.parametrize("kind", ["csv", "xlsx", "branch"])
def test_delete_run_removes_only_its_output_and_prevents_replay(desktop, kind):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Blank", "source_path": normalized, "steps": [],
    })
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    if kind == "xlsx":
        book = Workbook()
        book.active.append(["name", "id"])
        book.active.append(["Alice", "001"])
        data = io.BytesIO()
        book.save(data)
        source, _ = upload("a", "input.xlsx", data.getvalue())
    if kind == "branch":
        graph = {"nodes": [], "outputs": [{"name": "all", "node": "main", "rules": []}]}
        branch = client.post(f"{endpoint}/save-branch-version", headers=headers("a"), json={"graph": graph})
        assert branch.status_code == 200, branch.text
        endpoint = f"/desktop/reusable-workflows/{branch.json()['workflow']['id']}"
        assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    runs = []
    for _ in range(2):
        review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
        assert review.status_code == 200, review.text
        token = review.json()["review_token"]
        response = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True})
        assert response.status_code == 200, response.text
        runs.append((response.json()["run"], token))
    run, token = runs[0]
    delete_url = f"/desktop/reusable-workflows/history/{run['id']}/delete"
    assert client.post(delete_url, headers=headers("a"), json={"confirm": False}).status_code == 400
    assert client.post(delete_url, headers=headers("b"), json={"confirm": True}).status_code == 404
    assert client.post(delete_url, headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True}).status_code == 409
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    assert [item["id"] for item in history] == [runs[1][0]["id"]]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        suffix = ".branchpack" if kind == "branch" else f".{kind}"
        path = main.OUTPUTS_DIR / f"{run['id']}{suffix}"
        assert not desktop_vault.exists(path)
        assert not desktop_vault.exists(path.with_name(path.name + ".meta.json"))
        assert desktop_vault.exists(main.OUTPUTS_DIR / f"{runs[1][0]['id']}{suffix}")
        assert desktop_vault.exists(main.HISTORY_DIR / f"workflowused_{run['id'].removeprefix('workflowrun_')}.json")
    if kind == "branch":
        assert client.get(f"/desktop/reusable-workflows/history/{run['id']}/outputs/all", headers=headers("a")).status_code == 404
    else:
        assert client.get("/download", headers=headers("a"), params={"path": run["output_path"]}).status_code == 404


def test_delete_run_blocks_interrupted_and_incomplete_bundle(desktop):
    client, headers, _ = desktop
    run_id = f"workflowrun_{uuid4().hex}"
    url = f"/desktop/reusable-workflows/history/{run_id}/delete"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.HISTORY_DIR / f"{run_id}.json"
        bundle = main.OUTPUTS_DIR / f"{run_id}.branchpack"
        run = {"id": run_id, "type": "reusable_workflow_run", "status": "running",
               "owner": {"user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}}
        main._write_record(path, run)
        desktop_vault.write_encrypted_bytes(bundle, b"incomplete")
    assert client.post(url, headers=headers("a"), json={"confirm": True}).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        run["status"] = "failed"
        main._write_record(path, run)
    assert client.post(url, headers=headers("a"), json={"confirm": True}).status_code == 409
    candidates = client.post("/desktop/reusable-workflows/cleanup/inspect", headers=headers("a")).json()["candidates"]
    assert any(item["id"] == run_id for item in candidates)
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert desktop_vault.exists(path) and desktop_vault.exists(bundle)
    item = next(item for item in candidates if item["id"] == run_id)
    removed = client.post("/desktop/reusable-workflows/cleanup/remove", headers=headers("a"), json={
        "cleanup_id": run_id, "folder_identity": item["folder_identity"], "file_identity": item["file_identity"], "confirm": True,
    })
    assert removed.status_code == 200, removed.text
    assert client.post(url, headers=headers("a"), json={"confirm": True}).status_code == 200


def test_delete_blocked_run_preserves_schedule_and_delivery_cleanup(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    schedule_response = client.post("/desktop/reusable-workflows/automatic-schedules", headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert schedule_response.status_code == 200, schedule_response.text
    schedule_id = schedule_response.json()["schedule"]["id"]
    run_id = f"workflowrun_{uuid4().hex}"
    cleanup_id = f"workflowcleanup_{uuid4().hex}"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        run_path = main.HISTORY_DIR / f"{run_id}.json"
        schedule_path = main.RECIPES_DIR / f"{schedule_id}.json"
        schedule = main._read_record(schedule_path)
        schedule["last_result"] = {"status": "blocked", "run_id": run_id}
        main._write_record(schedule_path, schedule)
        cleanup_path = main.HISTORY_DIR / f"{cleanup_id}.json"
        cleanup = {"id": cleanup_id, "type": "workflow_delivery_cleanup"}
        main._write_record(cleanup_path, cleanup)
        main._write_record(run_path, {"id": run_id, "type": "reusable_workflow_run", "status": "blocked",
                                    "owner": {"user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}})
    response = client.post(f"/desktop/reusable-workflows/history/{run_id}/delete", headers=headers("a"), json={"confirm": True})
    assert response.status_code == 200, response.text
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert main._read_record(schedule_path) == schedule
        assert main._read_record(cleanup_path) == cleanup


def test_delete_run_can_retry_after_partial_output_removal(desktop, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    token = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).json()["review_token"]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True}).json()["run"]
    output = Path(run["output_path"])
    owner = output.with_name(output.name + ".meta.json")
    delete = desktop_vault.delete

    def fail_owner(path):
        if path == owner:
            raise OSError("simulated failure")
        delete(path)

    monkeypatch.setattr(desktop_vault, "delete", fail_owner)
    url = f"/desktop/reusable-workflows/history/{run['id']}/delete"
    response = client.post(url, headers=headers("a"), json={"confirm": True})
    assert response.status_code == 500 and "incomplete" in response.json()["detail"]
    assert not desktop_vault.exists(output) and desktop_vault.exists(owner)
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"][0]["id"] == run["id"]
    monkeypatch.setattr(desktop_vault, "delete", delete)
    assert client.post(url, headers=headers("a"), json={"confirm": True}).status_code == 200
    assert not desktop_vault.exists(owner)
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True}).status_code == 409


def test_changed_input_and_unsupported_steps_are_rejected(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "source.csv", b"name,id\n Alice ,001\n")
    bad = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Bad", "source_path": normalized,
        "steps": [{"action": "join", "column": None, "params": {}}],
    })
    assert bad.status_code == 400
    saved = create_workflow(client, headers("a"), normalized)
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    desktop_vault.write_encrypted_bytes(Path(source), b"name,id\nChanged,001\n")
    result = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert result.status_code == 409
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []


def test_missing_columns_fail_before_review_and_other_account_file_is_rejected(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    missing, _ = upload("a", "missing.csv", b"name\nBob\n")
    other, _ = upload("b", "other.csv", b"name,id\nBob,002\n")
    saved = create_workflow(client, headers("a"), normalized)
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}/review"
    assert client.post(endpoint, headers=headers("a"), json={"source_path": missing}).status_code == 400
    assert client.post(endpoint, headers=headers("a"), json={"source_path": other}).status_code == 404


def test_column_mapping_is_reviewed_and_used_in_output(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    source, _ = upload("a", "new.csv", b"Customer,Number\n BOB ,002\n")
    saved = create_workflow(client, headers("a"), normalized)
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    invalid = client.post(f"{endpoint}/review", headers=headers("a"), json={
        "source_path": source, "column_mapping": {"name": "Customer", "id": "Customer"},
    })
    assert invalid.status_code == 400
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={
        "source_path": source, "column_mapping": {"name": "Customer", "id": "Number"},
    })
    assert review.status_code == 200, review.text
    assert review.json()["output_columns"] == ["name", "id"]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    assert desktop_vault.read_bytes(Path(run.json()["run"]["output_path"])) == b"name,id\nbob,002\n"


def test_new_version_is_immutable_and_requires_same_account(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = create_workflow(client, headers("a"), normalized).json()["workflow"]
    body = {
        "name": saved["name"], "source_path": normalized, "base_workflow_id": saved["id"],
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "upper"}}],
    }
    newer = client.post("/desktop/reusable-workflows", headers=headers("a"), json=body)
    assert newer.status_code == 200, newer.text
    assert newer.json()["workflow"]["version"] == 2
    library = client.get("/desktop/reusable-workflows", headers=headers("a")).json()["workflows"]
    assert {item["version"] for item in library} == {1, 2}
    old = next(item for item in library if item["id"] == saved["id"])
    assert old["steps"][0]["params"]["case"] == "lower"
    _, other_source = upload("b", "other.csv", b"name,id\nBob,002\n")
    assert client.post("/desktop/reusable-workflows", headers=headers("b"), json={
        **body, "source_path": other_source,
    }).status_code == 404


def test_failed_run_is_recorded_without_success_or_output(desktop, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text

    def fail(table, steps):
        raise RuntimeError("synthetic execution failure")

    monkeypatch.setattr(main.strict_workflow, "apply_steps", fail)
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 500
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    assert len(history) == 1
    assert history[0]["status"] == "failed"
    assert "output_path" not in history[0]


def test_draft_requires_explicit_approval(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Draft", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "upper"}}],
    })
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code == 403
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": False}).status_code == 400
    assert client.post(f"{endpoint}/approve", headers=headers("b"), json={"confirm": True}).status_code == 404
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code == 200


def test_real_desktop_upload_can_be_saved_and_reviewed(desktop):
    client, headers, _ = desktop
    upload = client.post(
        "/desktop/upload-stream",
        headers={**headers("a"), "X-FalconBroom-Filename": "customers.csv"},
        content=b"name,id\n Alice ,001\n",
    )
    assert upload.status_code == 200, upload.text
    payload = upload.json()
    saved = create_workflow(client, headers("a"), payload["path"])
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}/review"
    result = client.post(endpoint, headers=headers("a"), json={"source_path": payload["source_path"]})
    assert result.status_code == 200, result.text
    assert result.json()["after"] == [["alice", "001"]]


def test_archived_workflow_blocks_review_and_preserves_prior_version(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    archived = client.post(f"{endpoint}/archive", headers=headers("a"), json={"archive": True, "confirm": True})
    assert archived.status_code == 200
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code == 403
    restored = client.post(f"{endpoint}/archive", headers=headers("a"), json={"archive": False, "confirm": True})
    assert restored.status_code == 200
    assert restored.json()["workflow"]["status"] == "approved"
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).status_code == 200


def test_delete_archived_workflow_requires_confirmation_and_preserves_history(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source}).json()
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review["review_token"], "confirm": True,
    }).json()["run"]
    assert client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": False}).status_code == 400
    assert client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True}).status_code == 409
    assert client.post(f"{endpoint}/archive", headers=headers("a"), json={"archive": True, "confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/delete", headers=headers("b"), json={"confirm": True}).status_code == 404
    assert client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True}).status_code == 404
    assert client.get("/desktop/reusable-workflows", headers=headers("a")).json()["workflows"] == []
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"][0]["id"] == run["id"]
    assert desktop_vault.read_bytes(Path(run["output_path"])) == b"name,id\nalice,001\n"
    downloaded = client.get("/download", headers=headers("a"), params={"path": run["output_path"]})
    assert downloaded.status_code == 200 and downloaded.content == b"name,id\nalice,001\n"


def test_delete_workflow_requires_removing_schedules_and_last_family_cases(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    case = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={
        "name": "Example", "confirm_synthetic": True,
        "input_file": _case_file("csv", b"name,id\nAlice,001\n"),
        "expected_file": _case_file("csv", b"name,id\nalice,001\n"),
    }).json()["test_case"]
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    reminders = "/desktop/reusable-workflows/schedules"
    reminder = client.post(reminders, headers=headers("a"), json={
        "workflow_id": saved["id"], "input_kind": "vault", "input_path": source,
        "first_due": due, "interval_days": 1,
    }).json()["schedule"]
    automatic = "/desktop/reusable-workflows/automatic-schedules"
    response = client.post(automatic, headers=headers("a"), json={
        "workflow_id": saved["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": due, "interval_days": 1, "confirm": True,
    })
    assert response.status_code == 200, response.text
    schedule = response.json()["schedule"]
    assert client.post(f"{endpoint}/archive", headers=headers("a"), json={"archive": True, "confirm": True}).status_code == 200
    blocked = client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True})
    assert blocked.status_code == 409 and "schedules" in blocked.json()["detail"]
    assert client.post(f"{reminders}/{reminder['id']}/remove", headers=headers("a")).status_code == 200
    assert client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True}).status_code == 409
    assert client.post(f"{automatic}/{schedule['id']}/remove", headers=headers("a")).status_code == 200
    blocked = client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True})
    assert blocked.status_code == 409 and "test cases" in blocked.json()["detail"]
    assert client.delete(f"{endpoint}/test-cases/{case['id']}", headers=headers("a")).status_code == 200
    assert client.post(f"{endpoint}/delete", headers=headers("a"), json={"confirm": True}).status_code == 200


def test_delete_version_keeps_shared_cases_and_version_numbers_unique(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    case = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={
        "name": "Example", "confirm_synthetic": True,
        "input_file": _case_file("csv", b"name,id\nAlice,001\n"),
        "expected_file": _case_file("csv", b"name,id\nalice,001\n"),
    }).json()["test_case"]
    response = client.post(f"{endpoint}/save-structural-version", headers=headers("a"), json={
        "step": {"action": "insert_row", "column": None, "params": {"row": 2}},
    })
    assert response.status_code == 200, response.text
    second = response.json()["workflow"]
    second_endpoint = f"/desktop/reusable-workflows/{second['id']}"
    assert second["version"] == 2
    assert client.post(f"{second_endpoint}/archive", headers=headers("a"), json={"archive": True, "confirm": True}).status_code == 200
    assert client.post(f"{second_endpoint}/delete", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.get(f"{endpoint}/test-cases", headers=headers("a")).json()["test_cases"][0]["id"] == case["id"]
    third = client.post(f"{endpoint}/save-structural-version", headers=headers("a"), json={
        "step": {"action": "insert_row", "column": None, "params": {"row": 2}},
    })
    assert third.status_code == 200 and third.json()["workflow"]["version"] == 3


def test_expired_review_cannot_run(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    payload = jwt.decode(review.json()["review_token"], main._reusable_workflow_key(), algorithms=["HS256"])
    now = datetime.now(timezone.utc)
    payload["iat"] = int((now - timedelta(minutes=20)).timestamp())
    payload["exp"] = int((now - timedelta(minutes=10)).timestamp())
    expired = jwt.encode(payload, main._reusable_workflow_key(), algorithm="HS256")
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": expired, "confirm": True}).status_code == 400
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []


def test_reminders_are_encrypted_account_scoped_and_require_acknowledgement(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    other, _ = upload("b", "other.csv", b"name,id\nBob,002\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/schedules"
    payload = {
        "workflow_id": workflow["id"], "input_kind": "vault", "input_path": source,
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 7,
    }
    assert client.post(endpoint, headers=headers("a"), json={**payload, "input_path": other}).status_code == 404
    assert client.post(endpoint, headers=headers("a"), json={**payload, "first_due": "2026-01-01T00:00:00"}).status_code == 400
    assert client.post(endpoint, headers=headers("a"), json={**payload, "interval_days": 2}).status_code == 400
    assert client.post(endpoint, headers=headers("b"), json=payload).status_code == 404
    response = client.post(endpoint, headers=headers("a"), json=payload)
    assert response.status_code == 200, response.text
    schedule = response.json()["schedule"]
    schedule_id = schedule["id"]
    assert client.get(endpoint, headers=headers("b")).json()["schedules"] == []
    assert client.get("/recipes", headers=headers("a")).json()["recipes"] == []
    assert client.get(f"/recipes/{schedule_id}", headers=headers("a")).status_code == 404
    assert client.post(f"{endpoint}/{schedule_id}/acknowledge", headers=headers("a")).status_code == 400
    assert client.post(f"{endpoint}/{schedule_id}/remove", headers=headers("b")).status_code == 404
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{schedule_id}.json"
        assert not path.exists()
        assert desktop_vault.encrypted_path(path).exists()
        schedule["next_due"] = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat()
        main._write_record(path, schedule)
    acknowledged = client.post(f"{endpoint}/{schedule_id}/acknowledge", headers=headers("a"))
    assert acknowledged.status_code == 200
    next_due = datetime.fromisoformat(acknowledged.json()["schedule"]["next_due"])
    assert datetime.now(timezone.utc) < next_due <= datetime.now(timezone.utc) + timedelta(days=7)
    assert client.post(f"{endpoint}/{schedule_id}/remove", headers=headers("a")).status_code == 200
    assert client.get(endpoint, headers=headers("a")).json()["schedules"] == []


def test_folder_reminder_does_not_read_the_folder(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    response = client.post("/desktop/reusable-workflows/schedules", headers=headers("a"), json={
        "workflow_id": workflow["id"], "input_kind": "folder",
        "input_path": r"Z:\not-accessed",
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1,
    })
    assert response.status_code == 200, response.text
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{response.json()['schedule']['id']}.json"
        assert b"not-accessed" not in desktop_vault.encrypted_path(path).read_bytes()


def test_review_and_run_xlsx_preserves_formatting(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "lower"}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append([" BOB ", "002"])
    book.active["A2"].font = Font(bold=True)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    response = client.post("/desktop/upload-stream", headers={
        **headers("a"), "X-FalconBroom-Filename": "customers.xlsx",
    }, content=stream.getvalue())
    assert response.status_code == 200, response.text
    source = response.json()["source_path"]
    assert client.post(f"{endpoint}/review", headers=headers("b"), json={"source_path": source}).status_code == 404
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["bob", "002"]]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    path = Path(run.json()["run"]["output_path"])
    assert path.suffix == ".xlsx" and not path.exists()
    result = load_workbook(io.BytesIO(desktop_vault.read_bytes(path)))
    assert result.active["A2"].value == "bob" and result.active["A2"].font.bold
    result.close()
    assert desktop_vault.read_bytes(Path(source)) == stream.getvalue()
    downloaded = client.get("/download", headers=headers("a"), params={"path": str(path)})
    assert downloaded.status_code == 200 and downloaded.content == desktop_vault.read_bytes(path)
    encrypted = client.post("/desktop/encrypted-download", headers=headers("a"), json={
        "path": str(path), "password": "test passphrase 123456789",
    })
    assert encrypted.status_code == 200
    with pyzipper.AESZipFile(io.BytesIO(encrypted.content)) as archive:
        archive.setpassword(b"test passphrase 123456789")
        assert archive.read("export.xlsx") == downloaded.content
    identity = main.workflow_schedule_files.folder_identity(str(tmp_path))
    delivery = client.post(f"/desktop/reusable-workflows/history/{run.json()['run']['id']}/deliver-local",
                           headers=headers("a"), json={"output_folder": str(tmp_path),
                                                      "output_folder_identity": identity, "confirm": True})
    assert delivery.status_code == 200, delivery.text
    assert Path(delivery.json()["path"]).read_bytes() == downloaded.content


def test_manual_local_delivery_is_owned_confirmed_and_resists_folder_replacement(desktop, tmp_path, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    completed = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert completed.status_code == 200, completed.text
    run = completed.json()["run"]
    delivery = f"/desktop/reusable-workflows/history/{run['id']}/deliver-local"
    folder = tmp_path / "delivery"
    folder.mkdir()
    inspection = client.post("/desktop/reusable-workflows/delivery/inspect-folder", headers=headers("a"),
                             json={"output_folder": str(folder)})
    assert inspection.status_code == 200, inspection.text
    body = {"output_folder": str(folder), "output_folder_identity": inspection.json()["identity"], "confirm": True}
    assert client.post(delivery, headers=headers("b"), json=body).status_code == 404
    assert client.post(delivery, headers=headers("a"), json={**body, "confirm": False}).status_code == 400
    assert client.post(delivery, headers=headers("a"), json={**body, "output_folder_identity": {}}).status_code == 400
    moved = tmp_path / "original"
    folder.rename(moved)
    folder.mkdir()
    assert client.post(delivery, headers=headers("a"), json=body).status_code == 400
    assert not list(folder.iterdir()) and not list(moved.iterdir())
    body["output_folder_identity"] = main.workflow_schedule_files.folder_identity(str(folder))
    windows = main.workflow_schedule_files.workflow_delivery_windows
    rename = windows._rename
    def try_folder_swap(*args):
        with pytest.raises(OSError):
            folder.rename(tmp_path / "during-write")
        return rename(*args)
    monkeypatch.setattr(windows, "_rename", try_folder_swap)
    result = client.post(delivery, headers=headers("a"), json=body)
    assert result.status_code == 200, result.text
    path = Path(result.json()["path"])
    assert path == folder / f"{run['id']}.csv" and path.read_bytes() == b"name,id\nalice,001\n"
    assert client.post(delivery, headers=headers("a"), json=body).status_code == 400
    assert path.read_bytes() == b"name,id\nalice,001\n"
    path.unlink()
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        large_output = b"x" * (20 * 1024 * 1024 + 1)
        desktop_vault.write_encrypted_bytes(Path(run["output_path"]), large_output)
    delivered_large_output = client.post(delivery, headers=headers("a"), json=body)
    assert delivered_large_output.status_code == 200, delivered_large_output.text
    assert path.read_bytes() == large_output
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        history_path = main.HISTORY_DIR / f"{run['id']}.json"
        stored = main._read_record(history_path)
        stored["status"] = "running"
        main._write_record(history_path, stored)
    assert client.post(delivery, headers=headers("a"), json=body).status_code == 404


def test_reviewed_cleanup_removes_only_the_confirmed_recorded_temporary_file(desktop, tmp_path, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    }).json()["run"]
    windows = main.workflow_schedule_files.workflow_delivery_windows
    identity = main.workflow_schedule_files.folder_identity(str(tmp_path))
    with monkeypatch.context() as patch:
        def fail_rename(*args):
            raise windows.DeliveryError("Simulated interruption")
        def fail_cleanup(*args):
            raise windows.DeliveryError("Simulated cleanup failure")
        patch.setattr(windows, "_rename", fail_rename)
        patch.setattr(windows, "_delete_on_close", fail_cleanup)
        failed = client.post(f"/desktop/reusable-workflows/history/{run['id']}/deliver-local", headers=headers("a"),
                             json={"output_folder": str(tmp_path), "output_folder_identity": identity, "confirm": True})
        assert failed.status_code == 400
    inspect = "/desktop/reusable-workflows/cleanup/inspect"
    remove = "/desktop/reusable-workflows/cleanup/remove"
    assert client.post(inspect, headers=headers("b")).json()["candidates"] == []
    candidate = client.post(inspect, headers=headers("a")).json()["candidates"][0]
    assert candidate["state"] == "available"
    leftover = tmp_path / candidate["name"]
    assert leftover.is_file()
    body = {"cleanup_id": candidate["id"], "file_identity": candidate["file_identity"], "confirm": True}
    assert client.post(remove, headers=headers("b"), json=body).status_code == 404
    assert client.post(remove, headers=headers("a"), json={**body, "confirm": False}).status_code == 400
    assert client.post(remove, headers=headers("a"), json={**body, "file_identity": {}}).status_code == 409
    assert leftover.is_file()
    assert client.post(remove, headers=headers("a"), json=body).status_code == 200
    assert not leftover.exists()
    assert client.post(inspect, headers=headers("a")).json()["candidates"] == []


def test_reviewed_cleanup_preserves_completed_bundles_and_rechecks_run_status(desktop):
    client, headers, _ = desktop
    running_id = f"workflowrun_{uuid4().hex}"
    complete_id = f"workflowrun_{uuid4().hex}"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        for run_id, status in ((running_id, "running"), (complete_id, "completed")):
            main._write_record(main.HISTORY_DIR / f"{run_id}.json", {
                "id": run_id, "type": "reusable_workflow_run", "status": status,
                "owner": {"user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
            })
            desktop_vault.write_encrypted_bytes(main.OUTPUTS_DIR / f"{run_id}.branchpack", b"bundle")
    inspect = "/desktop/reusable-workflows/cleanup/inspect"
    remove = "/desktop/reusable-workflows/cleanup/remove"
    candidates = client.post(inspect, headers=headers("a")).json()["candidates"]
    assert [item["id"] for item in candidates] == [running_id]
    item = candidates[0]
    body = {"cleanup_id": running_id, "file_identity": item["file_identity"],
            "folder_identity": item["folder_identity"], "confirm": True}
    assert client.post(remove, headers=headers("b"), json=body).status_code == 404
    assert client.post(remove, headers=headers("a"), json={**body, "file_identity": {}}).status_code == 400
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.HISTORY_DIR / f"{running_id}.json"
        run = main._read_record(path)
        run["status"] = "completed"
        main._write_record(path, run)
    assert client.post(remove, headers=headers("a"), json=body).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        run["status"] = "running"
        main._write_record(path, run)
    assert client.post(remove, headers=headers("a"), json=body).status_code == 200
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert not desktop_vault.exists(main.OUTPUTS_DIR / f"{running_id}.branchpack")
        assert desktop_vault.exists(main.OUTPUTS_DIR / f"{complete_id}.branchpack")


def test_cleanup_rechecks_missing_files_and_folder_identity(desktop, tmp_path):
    client, headers, _ = desktop
    folder = tmp_path / "delivery"
    folder.mkdir()
    folder_id = main.workflow_schedule_files.folder_identity(str(folder))
    cleanup_id = f"workflowcleanup_{uuid4().hex}"
    name = f".falconbroom-{uuid4().hex}.tmp"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        main._write_record(main.HISTORY_DIR / f"{cleanup_id}.json", {
            "id": cleanup_id, "type": "workflow_delivery_cleanup",
            "owner": {"user_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"},
            "folder": str(folder), "folder_identity": folder_id, "temporary_name": name,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    inspect = "/desktop/reusable-workflows/cleanup/inspect"
    remove = "/desktop/reusable-workflows/cleanup/remove"
    missing = client.post(inspect, headers=headers("a")).json()["candidates"][0]
    assert missing["state"] == "missing"
    (folder / name).write_bytes(b"synthetic")
    assert client.post(remove, headers=headers("a"), json={
        "cleanup_id": cleanup_id, "file_identity": None, "confirm": True,
    }).status_code == 409
    item = client.post(inspect, headers=headers("a")).json()["candidates"][0]
    moved = tmp_path / "original"
    folder.rename(moved)
    folder.mkdir()
    assert client.post(remove, headers=headers("a"), json={
        "cleanup_id": cleanup_id, "file_identity": item["file_identity"], "confirm": True,
    }).status_code == 409
    assert (moved / name).read_bytes() == b"synthetic"
    folder.rmdir()
    moved.rename(folder)
    assert client.post(remove, headers=headers("a"), json={
        "cleanup_id": cleanup_id, "file_identity": item["file_identity"], "confirm": True,
    }).status_code == 200
    assert not (folder / name).exists()


def test_chained_join_review_binds_both_inputs_and_records_results(desktop):
    client, headers, upload = desktop
    left, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\nBob,002\n")
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    other, _ = upload("b", "other.csv", b"id,region\n001,Other\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    join = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={
        "source_path": left, "join": {**join, "source_path": other},
    }).status_code == 404
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": left, "join": join})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "001", "001", "West"], ["bob", "002", "", ""]]
    token = review.json()["review_token"]
    desktop_vault.write_encrypted_bytes(Path(right), b"id,region\n001,Changed\n")
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": token, "confirm": True,
    }).status_code == 409
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": left, "join": join})
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    result = run.json()["run"]
    assert result["steps"][-1]["matched_rows"] == 1
    assert result["join"]["right_key"] == "id"
    assert desktop_vault.read_bytes(Path(result["output_path"])) == (
        b"name,id,right.id,right.region\nalice,001,001,Changed\nbob,002,,\n"
    )
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    }).status_code == 409


def test_saved_multi_join_chain_binds_every_input_and_reuses_settings(desktop):
    client, headers, upload = desktop
    left, normalized = upload("a", "customers.csv", b"name,id\n Alice ,001\n")
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    third, _ = upload("a", "sales.csv", b"region,sales\nWest,10\n")
    other, _ = upload("b", "other-sales.csv", b"region,sales\nWest,99\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    first = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    second = {"source_path": third, "left_key": "right.region", "right_key": "region", "join_type": "left"}
    settings = {**first, "additional_joins": [second]}
    assert client.post(f"{endpoint}/save-join-version", headers=headers("a"), json={
        **first, "additional_joins": [{**second, "source_path": other}],
    }).status_code == 404
    single = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=first)
    assert single.status_code == 200, single.text
    endpoint = f"/desktop/reusable-workflows/{single.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    saved = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=settings)
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["version"] == 3
    assert version["additional_join_templates"][0]["expected_columns"] == ["region", "sales"]
    assert "source_path" not in version["additional_join_templates"][0]
    endpoint = f"/desktop/reusable-workflows/{version['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    body = {"source_path": left, "join": first, "additional_joins": [second]}
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": left, "join": first}).status_code == 400
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={
        **body, "additional_joins": [{**second, "join_type": "inner"}],
    }).status_code == 400
    review = client.post(f"{endpoint}/review", headers=headers("a"), json=body)
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "001", "001", "West", "West", "10"]]
    token = review.json()["review_token"]
    desktop_vault.write_encrypted_bytes(Path(third), b"region,sales\nWest,20\n")
    assert client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": token, "confirm": True}).status_code == 409
    review = client.post(f"{endpoint}/review", headers=headers("a"), json=body)
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    result = run.json()["run"]
    assert len(result["additional_joins"]) == 1
    assert result["steps"][-1]["matched_rows"] == 1
    assert desktop_vault.read_bytes(Path(result["output_path"])) == (
        b"name,id,right.id,right.region,right2.region,right2.sales\nalice,001,001,West,West,20\n"
    )


def test_chain_supports_over_twenty_inputs_and_enforces_processing_budget(desktop, monkeypatch):
    client, headers, upload = desktop
    left, normalized = upload("a", "customers.csv", b"name,id\nAlice,001\n")
    stages = []
    for index in range(21):
        path, _ = upload("a", f"input{index}.csv", b"id\n001\n")
        stages.append({"source_path": path, "left_key": "id", "right_key": "id", "join_type": "left"})
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    saved = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json={
        **stages[0], "additional_joins": stages[1:],
    })
    assert saved.status_code == 200, saved.text
    endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    body = {"source_path": left, "join": stages[0], "additional_joins": stages[1:]}
    review = client.post(f"{endpoint}/review", headers=headers("a"), json=body)
    assert review.status_code == 200, review.text
    assert review.json()["output_columns"][-1] == "right21.id"
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    assert len(run.json()["run"]["additional_joins"]) == 20
    monkeypatch.setattr(main, "_WORKFLOW_CHAIN_MAX_BYTES", 8192)
    rejected = client.post(f"{endpoint}/review", headers=headers("a"), json=body)
    assert rejected.status_code == 400
    assert "processing limit" in rejected.json()["detail"]


def test_tsv_upload_and_join_use_exact_text_and_csv_output(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "customers.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    left = client.post("/desktop/upload-stream", headers={
        **headers("a"), "X-FalconBroom-Filename": "customers.tsv",
    }, content=b"name\tid\n Alice \t001\n")
    right = client.post("/desktop/upload-stream", headers={
        **headers("a"), "X-FalconBroom-Filename": "regions.tsv",
    }, content=b"id\tregion\n001\tWest\n")
    assert left.status_code == 200, left.text
    assert right.status_code == 200, right.text
    body = {
        "source_path": left.json()["source_path"],
        "join": {"source_path": right.json()["source_path"], "left_key": "id", "right_key": "id", "join_type": "left"},
    }
    review = client.post(f"{endpoint}/review", headers=headers("a"), json=body)
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "001", "001", "West"]]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    output = Path(run.json()["run"]["output_path"])
    assert output.suffix == ".csv"
    assert desktop_vault.read_bytes(output) == b"name,id,right.id,right.region\nalice,001,001,West\n"


def test_xlsx_join_uses_selected_sheet_and_rejects_formula_cells(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "customers.csv", b"name,id\nAlice,1\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    left = Workbook()
    left.active.append(["name", "id"])
    left.active.append([" Alice ", 1])
    stream = io.BytesIO()
    left.save(stream)
    left.close()
    left_path, _ = upload("a", "customers.xlsx", stream.getvalue())
    right = Workbook()
    right.active.title = "Other"
    right.active.append(["id", "region"])
    right.active.append([1, "wrong"])
    sheet = right.create_sheet("Data")
    sheet.append(["id", "region"])
    sheet.append([1, "West"])
    stream = io.BytesIO()
    right.save(stream)
    right.close()
    right_path, _ = upload("a", "regions.xlsx", stream.getvalue())
    join = {"source_path": right_path, "left_key": "id", "right_key": "id", "join_type": "left", "sheet_name": "Data"}
    body = {"source_path": left_path, "join": join}
    review = client.post(f"{endpoint}/review", headers=headers("a"), json=body)
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "1", "1", "West"]]
    saved = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=join)
    assert saved.status_code == 200, saved.text
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    output = Path(run.json()["run"]["output_path"])
    assert output.suffix == ".csv"
    assert desktop_vault.read_bytes(output) == b"name,id,right.id,right.region\nalice,1,1,West\n"
    formula_book = Workbook()
    formula_book.active.append(["id", "region"])
    formula_book.active.append([1, "=1+1"])
    stream = io.BytesIO()
    formula_book.save(stream)
    formula_book.close()
    formula_path, _ = upload("a", "formula.xlsx", stream.getvalue())
    rejected = client.post(f"{endpoint}/review", headers=headers("a"), json={
        "source_path": left_path, "join": {**join, "source_path": formula_path, "sheet_name": None},
    })
    assert rejected.status_code == 400
    assert "formula cells" in rejected.json()["detail"]


def test_json_and_parquet_uploads_are_encrypted_and_reusable_for_joins(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "customers.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    json_input = client.post(f"{endpoint}/upload-input", headers={
        **headers("a"), "X-FalconBroom-Filename": "customers.json",
    }, content=b'[{"name":" Alice ","id":"001"}]')
    assert json_input.status_code == 200, json_input.text
    left = Path(json_input.json()["source_path"])
    assert not left.exists() and desktop_vault.encrypted_path(left).exists()
    stream = io.BytesIO()
    pq.write_table(pa.table({"id": ["001"], "region": ["West"]}), stream)
    parquet_input = client.post(f"{endpoint}/upload-input", headers={
        **headers("a"), "X-FalconBroom-Filename": "regions.parquet",
    }, content=stream.getvalue())
    assert parquet_input.status_code == 200, parquet_input.text
    right = parquet_input.json()["source_path"]
    join = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    saved = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=join)
    assert saved.status_code == 200, saved.text
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": str(left), "join": join})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "001", "001", "West"]]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    assert desktop_vault.read_bytes(Path(run.json()["run"]["output_path"])) == (
        b"name,id,right.id,right.region\nalice,001,001,West\n"
    )
    denied = client.post(f"{endpoint}/upload-input", headers={
        **headers("b"), "X-FalconBroom-Filename": "other.json",
    }, content=b'[{"id":"001"}]')
    assert denied.status_code == 404
    invalid = client.post(f"{endpoint}/upload-input", headers={
        **headers("a"), "X-FalconBroom-Filename": "invalid.json",
    }, content=b'[{"id":"1","id":"2"}]')
    assert invalid.status_code == 400
    assert "duplicate" in invalid.json()["detail"].lower()


def test_review_shows_adjusted_formulas_after_deduplication(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "deduplicate", "column": "name", "params": {}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["same", "=SUM(B2:B4)"])
    book.active.append(["same", 2])
    book.active.append(["other", 3])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "dedup.xlsx", stream.getvalue())
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"][0] == ["same", "Formula: =SUM(B2:B3)"]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    assert run.json()["run"]["formula_count"] == 1
    path = Path(run.json()["run"]["output_path"])
    assert not path.exists() and desktop_vault.encrypted_path(path).exists()
    output = load_workbook(io.BytesIO(desktop_vault.read_bytes(path)))
    assert output.active["B2"].value == "=SUM(B2:B3)"
    output.close()


def test_structural_versions_delete_rows_by_number_or_value(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "lower"}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    step = {"action": "delete_row", "column": None, "params": {"row": 3}}
    assert client.post(f"{endpoint}/save-structural-version", headers=headers("b"), json={"step": step}).status_code == 404
    saved = client.post(f"{endpoint}/save-structural-version", headers=headers("a"), json={"step": step})
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["status"] == "draft"
    new_endpoint = f"/desktop/reusable-workflows/{version['id']}"
    assert client.post(f"{new_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append([" Alice ", "=B4"])
    book.active.append(["delete", 2])
    book.active.append(["keep", 3])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "rows.xlsx", stream.getvalue())
    review = client.post(f"{new_endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "Formula: =B3 (calculated: 3)"], ["keep", 3]]
    run = client.post(f"{new_endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    result = load_workbook(io.BytesIO(desktop_vault.read_bytes(Path(run.json()["run"]["output_path"]))))
    assert result.active["B2"].value == "=B3"
    result.close()
    conditional = client.post(f"{endpoint}/save-structural-version", headers=headers("a"), json={
        "step": {"action": "delete_rows_where", "column": "name", "params": {"equals": "delete"}},
    })
    assert conditional.status_code == 200, conditional.text
    conditional_endpoint = f"/desktop/reusable-workflows/{conditional.json()['workflow']['id']}"
    assert client.post(f"{conditional_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{conditional_endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "Formula: =B3 (calculated: 3)"], ["keep", 3]]


def test_structural_versions_insert_blank_rows_and_columns(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "lower"}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    for step in [
        {"action": "insert_column", "column": None, "params": {"position": 2, "new_name": "note"}},
        {"action": "insert_row", "column": None, "params": {"row": 3}},
    ]:
        saved = client.post(f"{endpoint}/save-structural-version", headers=headers("a"), json={"step": step})
        assert saved.status_code == 200, saved.text
        endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
        assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append([" Alice ", "=SUM(B2:B3)"])
    book.active.append(["Bob", 2])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "insert.xlsx", stream.getvalue())
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["output_columns"] == ["name", "note", "id"]
    assert review.json()["after"] == [["alice", None, "Formula: =SUM(C2:C4)"], [None, None, None], ["bob", None, 2]]
    assert review.json()["formula_count"] == 1
    assert review.json()["calculated_formula_count"] == 0
    assert review.json()["uncalculated_formulas"] == [{"sheet": "Sheet", "cell": "C2"}]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    assert run.json()["run"]["formula_count"] == 1
    path = Path(run.json()["run"]["output_path"])
    assert not path.exists() and desktop_vault.encrypted_path(path).exists()
    output = load_workbook(io.BytesIO(desktop_vault.read_bytes(path)))
    assert list(output.active.values) == [
        ("name", "note", "id"), ("alice", None, "=SUM(C2:C4)"), (None, None, None), ("bob", None, 2),
    ]
    assert output.calculation.fullCalcOnLoad and output.calculation.forceFullCalc
    output.close()


def test_formula_workbook_review_and_encrypted_run(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "lower"}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append([" BOB ", "=1+1"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "formula.xlsx", stream.getvalue())
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert review.json()["formula_count"] == 1
    assert review.json()["after"] == [["bob", "Formula: =1+1 (calculated: 2)"]]
    assert review.json()["calculated_formula_count"] == 1
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    result = run.json()["run"]
    assert result["formula_count"] == 1
    assert result["calculated_formula_count"] == 1
    path = Path(result["output_path"])
    assert not path.exists() and desktop_vault.encrypted_path(path).exists()
    output = load_workbook(io.BytesIO(desktop_vault.read_bytes(path)))
    assert output.active["B2"].value == "=1+1"
    output.close()
    values = load_workbook(io.BytesIO(desktop_vault.read_bytes(path)), data_only=True)
    assert values.active["B2"].value == 2
    values.close()


def test_multisheet_structural_review_and_encrypted_run(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "insert_row", "column": None, "params": {"row": 3}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["Alice", "=B3+1"])
    book.active.append(["Bob", 2])
    book.create_sheet("Summary")["A1"] = "='Sheet'!B3"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "multi.xlsx", stream.getvalue())
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Sheet"})
    assert review.status_code == 200, review.text
    assert review.json()["after"][0] == ["Alice", "Formula: =B4+1 (calculated: 3)"]
    assert review.json()["formula_count"] == review.json()["calculated_formula_count"] == 2
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    result = run.json()["run"]
    assert result["calculated_formula_count"] == 2
    path = Path(result["output_path"])
    assert not path.exists() and desktop_vault.encrypted_path(path).exists()
    content = desktop_vault.read_bytes(path)
    formulas = load_workbook(io.BytesIO(content))
    assert formulas["Summary"]["A1"].value == "='Sheet'!B4"
    formulas.close()
    values = load_workbook(io.BytesIO(content), data_only=True)
    assert values["Sheet"]["B2"].value == 3
    assert values["Summary"]["A1"].value == 2
    values.close()


def test_multisheet_review_and_run_preserves_other_sheet(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "name", "params": {"case": "lower"}}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.title = "Notes"
    book.active.append(["keep"])
    sheet = book.create_sheet("Data")
    sheet.append(["name", "id"])
    sheet.append([" BOB ", 42])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    uploaded = client.post("/desktop/upload-stream", headers={
        **headers("a"), "X-FalconBroom-Filename": "multi.xlsx",
    }, content=stream.getvalue())
    assert uploaded.status_code == 200, uploaded.text
    path = uploaded.json()["source_path"]
    sheets = client.post(f"{endpoint}/sheets", headers=headers("a"), json={"source_path": path})
    assert sheets.json()["sheets"] == ["Notes", "Data"]
    assert client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": path}).status_code == 400
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": path, "sheet_name": "Data"})
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["bob", 42]]
    run = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    output = load_workbook(io.BytesIO(desktop_vault.read_bytes(Path(run.json()["run"]["output_path"]))))
    assert output["Notes"]["A1"].value == "keep"
    assert output["Data"]["A2"].value == "bob" and output["Data"]["B2"].value == 42
    output.close()


def test_saved_join_version_requires_approval_and_reuses_settings_with_new_files(desktop):
    client, headers, upload = desktop
    left, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    updated_right, _ = upload("a", "next.csv", b"id,region\n001,East\n")
    missing, _ = upload("a", "missing.csv", b"id\n001\n")
    other, _ = upload("b", "other.csv", b"id,region\n001,Other\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    settings = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    assert client.post(f"{endpoint}/save-join-version", headers=headers("b"), json=settings).status_code == 404
    assert client.post(f"{endpoint}/save-join-version", headers=headers("a"), json={**settings, "source_path": other}).status_code == 404
    saved = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=settings)
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["version"] == 2 and version["status"] == "draft"
    assert version["join_template"]["expected_columns"] == ["id", "region"]
    assert "source_path" not in version["join_template"]
    new_endpoint = f"/desktop/reusable-workflows/{version['id']}"
    body = {"source_path": left, "join": {**settings, "source_path": updated_right}}
    assert client.post(f"{new_endpoint}/review", headers=headers("a"), json=body).status_code == 403
    assert client.post(f"{new_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{new_endpoint}/review", headers=headers("a"), json={"source_path": left}).status_code == 400
    assert client.post(f"{new_endpoint}/review", headers=headers("a"), json={
        **body, "join": {**body["join"], "join_type": "inner"},
    }).status_code == 400
    assert client.post(f"{new_endpoint}/review", headers=headers("a"), json={
        **body, "join": {**body["join"], "source_path": missing},
    }).status_code == 400
    review = client.post(f"{new_endpoint}/review", headers=headers("a"), json=body)
    assert review.status_code == 200, review.text
    assert review.json()["after"] == [["alice", "001", "001", "East"]]
    run = client.post(f"{new_endpoint}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True,
    })
    assert run.status_code == 200, run.text
    library = client.get("/desktop/reusable-workflows", headers=headers("a")).json()["workflows"]
    assert "join_template" not in next(item for item in library if item["id"] == base["id"])


@pytest.mark.parametrize("severity", ["warn", "block"])
def test_financial_quality_rule_in_manual_and_automatic_runs(desktop, tmp_path, severity):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,1\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    draft = client.post(f"/desktop/reusable-workflows/{base['id']}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "total_matches", "column": "id", "expected": "1", "severity": severity}],
    }).json()["workflow"]
    workflow_endpoint = f"/desktop/reusable-workflows/{draft['id']}"
    assert client.post(f"{workflow_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source, _ = upload("a", "bad.csv", b"name,id\nBob,2\n")
    reviewed = client.post(f"{workflow_endpoint}/review", headers=headers("a"), json={"source_path": source})
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["quality_blocked"] == (severity == "block")
    manual = client.post(f"{workflow_endpoint}/run", headers=headers("a"), json={
        "review_token": reviewed.json()["review_token"], "confirm": True,
    })
    assert manual.status_code == (422 if severity == "block" else 200)
    local = tmp_path / "scheduled.csv"
    local.write_bytes(b"name,id\nAlice,1\n")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": draft["id"], "inputs": [{"kind": "local", "path": str(local)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    local.write_bytes(b"name,id\nBob,2\n")
    _make_automatic_schedule_due(saved.json()["schedule"])
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["last_result"]["status"] == ("blocked" if severity == "block" else "completed")
    assert result["last_result"].get("quality_warnings", 0) == (1 if severity == "warn" else 0)


@pytest.mark.parametrize("severity", ["warn", "block"])
def test_cross_file_financial_matching_in_manual_and_scheduled_runs(desktop, severity):
    client, headers, upload = desktop
    left, normalized = upload("a", "left.csv", b"name,id,amount\nAlice,1,10\nBob,2,5\n")
    right, _ = upload("a", "right.csv", b"id,paid\n1,9\n3,5\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    join = {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}
    joined = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json=join)
    assert joined.status_code == 200, joined.text
    joined_url = f"/desktop/reusable-workflows/{joined.json()['workflow']['id']}"
    assert client.post(f"{joined_url}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    configuration = {"stage": 1, "rule": {"left_amount": "amount", "right_amount": "paid",
                                               "tolerance": "0", "severity": severity}}
    assert client.post(f"{joined_url}/save-financial-match-version", headers=headers("b"), json=configuration).status_code == 404
    saved = client.post(f"{joined_url}/save-financial-match-version", headers=headers("a"), json=configuration)
    assert saved.status_code == 200, saved.text
    workflow_id = saved.json()["workflow"]["id"]
    endpoint = f"/desktop/reusable-workflows/{workflow_id}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    reviewed = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": left, "join": join})
    assert reviewed.status_code == 200, reviewed.text
    finding = reviewed.json()["quality_findings"][0]
    assert finding["counts"]["amount_differences"] == 1
    assert finding["counts"]["left_unmatched_keys"] == finding["counts"]["right_unmatched_keys"] == 1
    assert reviewed.json()["quality_blocked"] == (severity == "block")
    result = client.post(f"{endpoint}/run", headers=headers("a"), json={
        "review_token": reviewed.json()["review_token"], "confirm": True,
    })
    assert result.status_code == (422 if severity == "block" else 200)
    copied = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json=join)
    assert copied.status_code == 200 and copied.json()["workflow"]["financial_matches"] == saved.json()["workflow"]["financial_matches"]
    removed = client.post(f"{endpoint}/save-financial-match-version", headers=headers("a"), json={"stage": 1, "rule": None})
    assert removed.status_code == 200 and removed.json()["workflow"]["financial_matches"] == []
    incompatible = client.post(f"{endpoint}/save-structural-version", headers=headers("a"), json={
        "step": {"action": "drop_column", "column": "amount", "params": {}},
    })
    assert incompatible.status_code == 200, incompatible.text
    broken_id = incompatible.json()["workflow"]["id"]
    rejected = client.post(f"/desktop/reusable-workflows/{broken_id}/approve", headers=headers("a"), json={"confirm": True})
    assert rejected.status_code == 400
    case = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={
        "name": "Cross-file check",
        "input_file": _case_file("csv", b"name,id,amount\nAlice,1,10\nBob,2,5\n"),
        "join_inputs": [_case_file("csv", b"id,paid\n1,9\n3,5\n")],
        "expected_file": _case_file("csv", b"name,id,amount,right.id,right.paid\nalice,1,10,1,9\nbob,2,5,,\n"),
        "expected_blocked": severity == "block", "confirm_synthetic": True,
    })
    assert case.status_code == 200, case.text
    checked = client.post(f"{endpoint}/test-cases/{case.json()['test_case']['id']}/run", headers=headers("a"))
    assert checked.status_code == 200 and checked.json()["passed"], checked.text
    assert checked.json()["quality_findings"][0]["counts"]["amount_differences"] == 1
    schedules = "/desktop/reusable-workflows/automatic-schedules"
    schedule = client.post(schedules, headers=headers("a"), json={
        "workflow_id": workflow_id, "inputs": [{"kind": "vault", "path": left}, {"kind": "vault", "path": right}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert schedule.status_code == 200, schedule.text
    _make_automatic_schedule_due(schedule.json()["schedule"])
    scheduled = client.post(f"{schedules}/tick", headers=headers("a")).json()["schedule"]
    assert scheduled["last_result"]["status"] == ("blocked" if severity == "block" else "completed")


def test_quality_rules_block_runs_and_runs_are_compared(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    rules = [{"type": "not_empty", "column": "id"}, {"type": "min_rows", "value": 1, "severity": "warn"}]
    assert client.post(f"{endpoint}/save-quality-version", headers=headers("b"), json={"rules": rules}).status_code == 404
    unknown = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={"rules": [{"type": "unique", "column": "nope"}]})
    assert unknown.status_code == 400
    saved = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={"rules": rules})
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["version"] == 2 and version["status"] == "draft" and version["quality_rules"][0]["severity"] == "block"
    new_endpoint = f"/desktop/reusable-workflows/{version['id']}"
    assert client.post(f"{new_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200

    bad, _ = upload("a", "bad.csv", b"name,id\nbob,\nSECRETNAME,7\n")
    review = client.post(f"{new_endpoint}/review", headers=headers("a"), json={"source_path": bad})
    assert review.status_code == 200, review.text
    body = review.json()
    assert body["quality_blocked"] and body["quality_findings"][0]["sample_rows"] == [2]
    assert body["comparison"] is None
    blocked = client.post(f"{new_endpoint}/run", headers=headers("a"), json={"review_token": body["review_token"], "confirm": True})
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["run"]["status"] == "blocked" and "output_path" not in blocked.json()["run"]
    assert client.post(f"{new_endpoint}/run", headers=headers("a"), json={"review_token": body["review_token"], "confirm": True}).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert not list(main.OUTPUTS_DIR.glob("workflowrun_*"))


    runs = []
    for name, content in (("one.csv", b"name,id\nbob,1\n"), ("two.csv", b"name,id\nann,1\ncy,2\nal,3\n")):
        source, _ = upload("a", name, content)
        review = client.post(f"{new_endpoint}/review", headers=headers("a"), json={"source_path": source}).json()
        assert not review["quality_blocked"]
        if runs:
            assert review["comparison"]["output_rows"]["change"] == 2
            assert review["comparison"]["previous_run_id"] == runs[0]
        run = client.post(f"{new_endpoint}/run", headers=headers("a"), json={"review_token": review["review_token"], "confirm": True})
        assert run.status_code == 200, run.text
        runs.append(run.json()["run"]["id"])
    assert run.json()["run"]["comparison"]["output_rows"]["percent"] == 200.0
    compared = client.post("/desktop/reusable-workflows/history/compare", headers=headers("a"), json={"run_id": runs[1], "other_run_id": runs[0]})
    assert compared.status_code == 200 and compared.json()["comparison"]["output_rows"]["current"] == 3
    assert client.post("/desktop/reusable-workflows/history/compare", headers=headers("b"), json={"run_id": runs[1], "other_run_id": runs[0]}).status_code == 404

    renamed, _ = upload("a", "renamed.csv", b"Name,ID,extra\nbob,1,x\n")
    again = client.post(f"{new_endpoint}/review", headers=headers("a"), json={"source_path": bad}).json()
    accepted = client.post(f"{new_endpoint}/run", headers=headers("a"), json={
        "review_token": again["review_token"], "confirm": True, "accept_quality_failures": True,
    })
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["run"]["quality_override"]["failed_rules"] == 1
    assert accepted.json()["run"]["status"] == "completed"
    matched = client.post(f"{new_endpoint}/match-columns", headers=headers("a"), json={"source_path": renamed})
    assert matched.status_code == 200, matched.text
    assert matched.json()["suggestions"]["id"] == {"suggested": "ID", "confidence": "high"}
    assert matched.json()["new_columns"] == ["extra"]
    assert client.post(f"{new_endpoint}/match-columns", headers=headers("b"), json={"source_path": renamed}).status_code == 404


def test_transform_versions_run_before_and_after_joins_and_suggestions_are_optional(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n002,East\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    keep = {"action": "filter_rows", "column": "name", "params": {"op": "not_empty", "mode": "keep"}}
    assert client.post(f"{endpoint}/save-transform-version", headers=headers("b"), json={"step": keep}).status_code == 404
    assert client.post(f"{endpoint}/save-transform-version", headers=headers("a"), json={"step": keep, "stage": "after_joins"}).status_code == 400
    assert client.post(f"{endpoint}/save-transform-version", headers=headers("a"), json={"step": {"action": "insert_row"}}).status_code == 400
    joined = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json={
        "source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}).json()["workflow"]
    approve = f"/desktop/reusable-workflows/{joined['id']}/approve"
    assert client.post(approve, headers=headers("a"), json={"confirm": True}).status_code == 200
    endpoint = f"/desktop/reusable-workflows/{joined['id']}"
    group = {"action": "group_summarize", "column": "right.region", "params": {"aggregations": [{"function": "count", "new_name": "Rows"}]}}
    assert client.post(f"{endpoint}/save-transform-version", headers=headers("a"), json={"step": group, "stage": "elsewhere"}).status_code == 400
    saved = client.post(f"{endpoint}/save-transform-version", headers=headers("a"), json={"step": group, "stage": "after_joins"})
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["post_steps"] == [group] and version["status"] == "draft"
    new_endpoint = f"/desktop/reusable-workflows/{version['id']}"
    assert client.post(f"{new_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source, _ = upload("a", "next.csv", b"name,id\nbob,001\nann,001\n")
    body = {"source_path": source, "join": {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"}}
    review = client.post(f"{new_endpoint}/review", headers=headers("a"), json=body)
    assert review.status_code == 200, review.text
    assert review.json()["output_columns"] == ["right.region", "Rows"]
    assert review.json()["after"] == [["West", "2"]]
    run = client.post(f"{new_endpoint}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert run.status_code == 200, run.text
    assert run.json()["run"]["output_columns"] == ["right.region", "Rows"]

    suggestions = client.post(f"{endpoint}/suggest-transforms", headers=headers("a"), json={"source_path": source})
    assert suggestions.status_code == 200, suggestions.text
    assert client.post(f"{endpoint}/suggest-transforms", headers=headers("b"), json={"source_path": source}).status_code == 404


def test_compare_output_values_requires_explicit_choice_and_account(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{workflow['id']}"
    runs = []
    for name in ("Alice", "Bob"):
        source, _ = upload("a", f"{name}.csv", f"name,id\n{name},001\n".encode())
        review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": source})
        assert review.status_code == 200, review.text
        run = client.post(f"{endpoint}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
        assert run.status_code == 200, run.text
        runs.append(run.json()["run"]["id"])
    body = {"other_run_id": runs[0], "run_id": runs[1], "key_column": "id", "columns": ["name"]}
    url = "/desktop/reusable-workflows/history/compare-values"
    counts = client.post(url, headers=headers("a"), json=body)
    assert counts.status_code == 200, counts.text
    assert counts.json()["comparison"]["changed_rows"] == 1
    assert "alice" not in counts.text
    reveal = client.post(url, headers=headers("a"), json={**body, "include_values": True})
    assert reveal.status_code == 200 and reveal.json()["comparison"]["samples"][0]["changes"][0]["after"] == "bob"
    assert client.post(url, headers=headers("b"), json=body).status_code == 404
    assert client.post(url, headers=headers("a"), json={**body, "columns": ["missing"]}).status_code == 400


def test_optional_input_profile_uses_owned_baseline_and_selected_mapping(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\n Alice ,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    baseline, _ = upload("a", "baseline.csv", b"name,id\nAlice,123\n")
    current, _ = upload("a", "current.csv", b"name,ID\nBob,private-value\n")
    url = f"/desktop/reusable-workflows/{workflow['id']}/compare-input-profiles"
    body = {"baseline_source_path": baseline, "source_path": current, "column_mapping": {"id": "ID"}}
    result = client.post(url, headers=headers("a"), json=body)
    assert result.status_code == 200, result.text
    changed = next(item for item in result.json()["profile"]["columns"] if item["column"] == "id")
    assert changed["column"] == "id" and changed["current"]["text"] == 1
    assert "private-value" not in result.text
    assert client.post(url, headers=headers("b"), json=body).status_code == 404
    assert client.post(url, headers=headers("a"), json={**body, "column_mapping": {}}).status_code == 400


def test_additional_sheet_quality_rules_are_explicit_and_enforced(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    book = Workbook()
    book.active.title = "Main"
    book.active.append(["name", "id"])
    book.active.append(["Alice", "001"])
    other = book.create_sheet("Other")
    other.append(["code", "amount"])
    other.append(["", 5])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source, _ = upload("a", "quality.xlsx", raw)
    rules = [{"sheet_name": "Other", "rules": [{"type": "not_empty", "column": "code", "severity": "block"},
                                                     {"type": "min_rows", "value": 2, "severity": "warn"}]}]
    body = {"rules": [], "sheet_rules": rules, "source_path": source, "main_sheet_name": "Main"}
    assert client.post(f"{endpoint}/save-quality-version", headers=headers("b"), json=body).status_code == 404
    assert client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={**body, "source_path": None}).status_code == 400
    assert client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={
        **body, "sheet_rules": [{"sheet_name": "Main", "rules": rules[0]["rules"]}],
    }).status_code == 400
    saved = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    target = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{target}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{target}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Other"}).status_code == 400
    csv_source, _ = upload("a", "other.csv", b"name,id\nAlice,001\n")
    assert client.post(f"{target}/review", headers=headers("a"), json={"source_path": csv_source}).status_code == 400
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Main"})
    assert review.status_code == 200, review.text
    findings = review.json()["quality_findings"]
    assert review.json()["quality_blocked"] and [item["sheet_name"] for item in findings] == ["Other", "Other"]
    blocked = client.post(f"{target}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert blocked.status_code == 422
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Main"})
    accepted = client.post(f"{target}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True, "accept_quality_failures": True,
    })
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["run"]["quality_override"]["failed_rules"] == 1
    edit = client.post(f"{target}/save-sheet-version", headers=headers("a"), json={
        "source_path": source, "sheet_name": "Other", "step": {"action": "drop_column", "column": "code", "params": {}},
    })
    assert edit.status_code == 400
    edit = client.post(f"{target}/save-sheet-version", headers=headers("a"), json={
        "source_path": source, "sheet_name": "Other", "step": {"action": "delete_row", "column": None, "params": {"row": 2}},
    })
    assert edit.status_code == 200, edit.text
    edit_endpoint = f"/desktop/reusable-workflows/{edit.json()['workflow']['id']}"
    assert client.post(f"{edit_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    edited_review = client.post(f"{edit_endpoint}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Main"})
    assert edited_review.status_code == 200, edited_review.text
    assert not edited_review.json()["quality_blocked"]
    assert [finding["severity"] for finding in edited_review.json()["quality_findings"]] == ["warn"]
    case = client.post(f"{target}/test-cases", headers=headers("a"), json={
        "name": "Worksheet quality", "confirm_synthetic": True, "expected_blocked": True,
        "input_file": _case_file("xlsx", raw, "Main"),
        "expected_file": _case_file("xlsx", desktop_vault.read_bytes(Path(accepted.json()["run"]["output_path"])), "Main"),
    })
    assert case.status_code == 200, case.text
    result = client.post(f"{target}/test-cases/{case.json()['test_case']['id']}/run", headers=headers("a"))
    assert result.status_code == 200 and result.json()["passed"], result.text
    assert result.json()["quality_findings"][0]["sheet_name"] == "Other"
    schedule_endpoint = "/desktop/reusable-workflows/automatic-schedules"
    schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": saved.json()["workflow"]["id"], "inputs": [{"kind": "vault", "path": source, "sheet_name": "Main"}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert schedule.status_code == 200, schedule.text
    _make_automatic_schedule_due(schedule.json()["schedule"])
    scheduled = client.post(f"{schedule_endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert scheduled["state"] == "paused" and scheduled["last_result"]["status"] == "blocked"

    right, _ = upload("a", "quality-join.csv", b"id,region\n001,West\n")
    joined = client.post(f"{target}/save-join-version", headers=headers("a"), json={
        "source_path": right, "left_key": "id", "right_key": "id", "join_type": "left",
    })
    assert joined.status_code == 200, joined.text
    assert joined.json()["workflow"]["sheet_quality_rules"][0]["sheet_name"] == "Other"
    join_endpoint = f"/desktop/reusable-workflows/{joined.json()['workflow']['id']}"
    assert client.post(f"{join_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    joined_review = client.post(f"{join_endpoint}/review", headers=headers("a"), json={
        "source_path": source, "sheet_name": "Main",
        "join": {"source_path": right, "left_key": "id", "right_key": "id", "join_type": "left"},
    })
    assert joined_review.status_code == 200, joined_review.text
    assert joined_review.json()["quality_blocked"] and joined_review.json()["quality_findings"][0]["sheet_name"] == "Other"
    joined_case = client.post(f"{join_endpoint}/test-cases", headers=headers("a"), json={
        "name": "Joined worksheet quality", "confirm_synthetic": True, "expected_blocked": True,
        "input_file": _case_file("xlsx", raw, "Main"),
        "join_inputs": [_case_file("csv", b"id,region\n001,West\n")],
        "expected_file": _case_file("csv", b"name,id,right.id,right.region\nalice,001,001,West\n"),
    })
    assert joined_case.status_code == 200, joined_case.text
    joined_result = client.post(f"{join_endpoint}/test-cases/{joined_case.json()['test_case']['id']}/run", headers=headers("a"))
    assert joined_result.status_code == 200 and joined_result.json()["passed"], joined_result.text


def test_quality_checks_locally_calculated_formulas_and_reports_unknowns(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    saved = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "number_range", "column": "id", "min": 5, "formula_policy": "warn"}],
    })
    assert saved.status_code == 200, saved.text
    target = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{target}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["Alice", "=2+2"])
    book.active.append(["Bob", "=IF(1,1,0)"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "formula-quality.xlsx", stream.getvalue())
    reviewed = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source})
    assert reviewed.status_code == 200, reviewed.text
    findings = reviewed.json()["quality_findings"]
    assert [(f["severity"], f["sample_rows"]) for f in findings] == [("warn", [3]), ("block", [2])]
    result = client.post(f"{target}/run", headers=headers("a"), json={
        "review_token": reviewed.json()["review_token"], "confirm": True, "accept_quality_failures": True,
    })
    assert result.status_code == 200, result.text
    assert result.json()["run"]["quality_findings"] == findings


def test_quality_formula_checks_additional_sheets(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    book = Workbook()
    book.active.title = "Main"
    book.active.append(["name", "id"])
    book.active.append(["Alice", "001"])
    sheet = book.create_sheet("Other")
    sheet.append(["amount"])
    sheet.append(["=2+2"])
    sheet.append(["=IF(1,1,0)"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "formula-sheet.xlsx", stream.getvalue())
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    saved = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={
        "rules": [], "source_path": source, "main_sheet_name": "Main",
        "sheet_rules": [{"sheet_name": "Other", "rules": [
            {"type": "number_range", "column": "amount", "min": 5, "severity": "warn", "formula_policy": "block"},
        ]}],
    })
    assert saved.status_code == 200, saved.text
    target = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{target}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    reviewed = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Main"})
    assert reviewed.status_code == 200, reviewed.text
    findings = reviewed.json()["quality_findings"]
    assert [(f["severity"], f["sample_rows"], f["sheet_name"]) for f in findings] == [
        ("block", [3], "Other"), ("warn", [2], "Other"),
    ]


def test_date_quality_threshold_controls_review_and_run(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,2024-01-01\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    saved = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "date_range", "column": "id", "format": "YYYY-MM-DD",
                   "min": "2024-01-01", "max_failure_percent": "25"}],
    })
    assert saved.status_code == 200, saved.text
    target = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{target}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    good, _ = upload("a", "threshold.csv", b"name,id\nA,2024-01-01\nB,bad\nC,2024-02-29\nD,2024-03-01\n")
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": good})
    assert review.status_code == 200 and not review.json()["quality_blocked"], review.text
    bad, _ = upload("a", "over-threshold.csv", b"name,id\nA,2024-01-01\nB,bad\nC,2023-02-01\nD,2024-03-01\n")
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": bad})
    assert review.status_code == 200 and review.json()["quality_blocked"], review.text
    finding = review.json()["quality_findings"][0]
    assert finding["failed_count"] == 2 and finding["evaluated_count"] == 4
    result = client.post(f"{target}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert result.status_code == 422


def test_branch_outputs_are_reviewed_and_published_as_a_single_owned_bundle(desktop, tmp_path):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\nBob,002\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    too_many = {**base, "quality_rules": [{"type": "min_rows", "value": 0}] * 50,
                "branch_graph": {"nodes": [], "outputs": [{"name": "all", "node": "result",
                                                            "rules": [{"type": "min_rows", "value": 0}]}]}}
    with pytest.raises(HTTPException, match="50 quality rules"):
        main._checked_workflow_graph(too_many)
    graph = {"nodes": [
        {"id": "alice", "type": "transform", "input": "main",
         "step": {"action": "filter_rows", "column": "name", "params": {"op": "equals", "mode": "keep", "value": "alice"}}},
    ], "outputs": [
        {"name": "all", "node": "result", "rules": []},
        {"name": "alice", "node": "alice", "rules": [{"type": "min_rows", "value": 2}]},
    ]}
    saved = client.post(f"{endpoint}/save-branch-version", headers=headers("a"), json={"graph": graph})
    assert saved.status_code == 200, saved.text
    target = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    assert client.post(f"{target}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source, _ = upload("a", "branches.csv", b"name,id\nAlice,001\nBob,002\n")
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source})
    assert review.status_code == 200, review.text
    assert [(item["name"], item["rows"]) for item in review.json()["output_manifest"]] == [("all", 2), ("alice", 1)]
    assert review.json()["quality_blocked"]
    blocked = client.post(f"{target}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert blocked.status_code == 422
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source})
    completed = client.post(f"{target}/run", headers=headers("a"), json={
        "review_token": review.json()["review_token"], "confirm": True, "accept_quality_failures": True,
    })
    assert completed.status_code == 200, completed.text
    run = completed.json()["run"]
    assert len(run["output_manifest"]) == 2 and "output_path" not in run
    url = f"/desktop/reusable-workflows/history/{run['id']}/outputs/alice"
    assert client.get(url, headers=headers("a")).content == b"name,id\nalice,001\n"
    assert client.get(url, headers=headers("b")).status_code == 404
    assert client.get(url.replace("alice", "unknown"), headers=headers("a")).status_code == 404
    password = "test-passphrase-long-enough"
    payload = {"run_id": run["id"], "output_name": "alice", "password": password}
    encrypted = client.post("/desktop/encrypted-download", headers=headers("a"), json=payload)
    assert encrypted.status_code == 200, encrypted.text
    with pyzipper.AESZipFile(io.BytesIO(encrypted.content)) as archive:
        archive.setpassword(password.encode())
        assert archive.read("export.csv") == b"name,id\nalice,001\n"
    assert client.post("/desktop/encrypted-download", headers=headers("b"), json=payload).status_code == 404
    case = client.post(f"{target}/test-cases", headers=headers("a"), json={
        "name": "Two branches", "confirm_synthetic": True, "expected_blocked": True,
        "input_file": _case_file("csv", b"name,id\nAlice,001\nBob,002\n"),
        "expected_outputs": {"all": _case_file("csv", b"name,id\nalice,001\nbob,002\n"),
                             "alice": _case_file("csv", b"name,id\nalice,001\n")},
    })
    assert case.status_code == 200, case.text
    tested = client.post(f"{target}/test-cases/{case.json()['test_case']['id']}/run", headers=headers("a"))
    assert tested.status_code == 200 and tested.json()["passed"], tested.text
    folder = tmp_path / "branch-delivery"
    folder.mkdir()
    good, _ = upload("a", "two-alices.csv", b"name,id\nAlice,001\nAlice,002\n")
    next_review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": good})
    comparison = next_review.json()["output_comparison"]
    assert {item["name"]: (item["previous_rows"], item["current_rows"]) for item in comparison["outputs"]} == {
        "all": (2, 2), "alice": (1, 2),
    }
    next_run = client.post(f"{target}/run", headers=headers("a"), json={
        "review_token": next_review.json()["review_token"], "confirm": True,
    })
    assert next_run.status_code == 200, next_run.text
    compare_url = "/desktop/reusable-workflows/history/compare-values"
    compare_body = {"other_run_id": run["id"], "run_id": next_run.json()["run"]["id"],
                    "output_name": "all", "key_column": "id", "columns": ["name"]}
    counts = client.post(compare_url, headers=headers("a"), json=compare_body)
    assert counts.status_code == 200, counts.text
    assert counts.json()["comparison"]["changed_rows"] == 1
    assert "samples" not in counts.json()["comparison"]
    values = client.post(compare_url, headers=headers("a"), json={**compare_body, "include_values": True})
    assert values.status_code == 200 and values.json()["comparison"]["samples"][0]["changes"][0]["after"] == "alice"
    assert client.post(compare_url, headers=headers("a"), json={**compare_body, "output_name": "missing"}).status_code == 404
    assert client.post(compare_url, headers=headers("a"), json={**compare_body, "output_name": None}).status_code == 400
    assert client.post(compare_url, headers=headers("b"), json=compare_body).status_code == 404
    schedule_endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved_schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": saved.json()["workflow"]["id"], "inputs": [{"kind": "vault", "path": good}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "output_folder": str(folder), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(folder)), "delivery_format": "encrypted_zip", "delivery_outputs": ["alice"],
        "remember_passphrase": True, "passphrase": password, "confirm": True,
    })
    assert saved_schedule.status_code == 200, saved_schedule.text
    schedule_id = saved_schedule.json()["schedule"]["id"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{schedule_id}.json"
        record = main._read_record(path)
        record["next_due"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        main._write_record(path, record)
    scheduled = client.post(f"{schedule_endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert scheduled["last_result"]["status"] == "completed", scheduled
    with pyzipper.AESZipFile(scheduled["last_result"]["delivery_path"]) as archive:
        archive.setpassword(password.encode())
        assert archive.namelist() == ["alice.csv"]
        assert archive.read("alice.csv") == b"name,id\nalice,001\nalice,002\n"
    blocked_schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": saved.json()["workflow"]["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "output_folder": str(folder), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(folder)), "delivery_outputs": ["all"], "confirm": True,
    })
    assert blocked_schedule.status_code == 200 and blocked_schedule.json()["quality_blocked"]
    _make_automatic_schedule_due(blocked_schedule.json()["schedule"])
    stopped = client.post(f"{schedule_endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert stopped["state"] == "paused" and stopped["last_result"]["status"] == "blocked"
    assert not (folder / f'{stopped["last_result"]["run_id"]}.zip').exists()
    plaintext_schedule = client.post(schedule_endpoint, headers=headers("a"), json={
        "workflow_id": saved.json()["workflow"]["id"], "inputs": [{"kind": "vault", "path": good}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "output_folder": str(folder), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(folder)), "delivery_outputs": ["all", "alice"], "confirm": True,
    })
    assert plaintext_schedule.status_code == 200, plaintext_schedule.text
    _make_automatic_schedule_due(plaintext_schedule.json()["schedule"])
    delivered = client.post(f"{schedule_endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert delivered["last_result"]["status"] == "completed", delivered
    with zipfile.ZipFile(delivered["last_result"]["delivery_path"]) as archive:
        assert archive.namelist() == ["all.csv", "alice.csv"]
        assert archive.read("alice.csv") == b"name,id\nalice,001\nalice,002\n"


def test_additional_worksheet_edits_are_reviewed_and_replayed(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    book = Workbook()
    main_sheet = book.active
    main_sheet.title = "Main"
    main_sheet.append(["name", "id"])
    main_sheet.append(["Alice", "='Other'!B3"])
    other = book.create_sheet("Other")
    other.append(["name", "amount"])
    other.append(["first", 3])
    other.append(["second", 7])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source, _ = upload("a", "book.xlsx", stream.getvalue())
    saved = client.post(f"{endpoint}/save-sheet-version", headers=headers("a"), json={
        "source_path": source, "sheet_name": "Other",
        "step": {"action": "delete_row", "column": None, "params": {"row": 2}},
    })
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["status"] == "draft"
    target = f"/desktop/reusable-workflows/{version['id']}"
    assert client.post(f"{target}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{target}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Other"}).status_code == 400
    review = client.post(f"{target}/review", headers=headers("a"), json={"source_path": source, "sheet_name": "Main"})
    assert review.status_code == 200, review.text
    assert review.json()["sheet_previews"][0]["after"] == [["second", 7]]
    assert review.json()["after"][0][1] == "Formula: ='Other'!B2 (calculated: 7)"
    run = client.post(f"{target}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert run.status_code == 200, run.text
    result = load_workbook(io.BytesIO(desktop_vault.read_bytes(Path(run.json()["run"]["output_path"]))))
    assert result["Other"]["A2"].value == "second"
    assert result["Main"]["B2"].value == "='Other'!B2"
    result.close()


def test_join_input_can_use_approved_independent_cleaning_snapshot(desktop):
    client, headers, upload = desktop
    _, main_normalized = upload("a", "main.csv", b"name,id\nAlice,001\n")
    _, right_normalized = upload("a", "right_sample.csv", b"name,id,region\n Alice ,9,West\n")
    base = create_workflow(client, headers("a"), main_normalized).json()["workflow"]
    cleaning = create_workflow(client, headers("a"), right_normalized).json()["workflow"]
    right, _ = upload("a", "right.csv", b"name,id,region\n ALICE ,9,West\n")
    left, _ = upload("a", "left.csv", b"name,id\nAlice,001\n")
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    join = {"source_path": right, "left_key": "name", "right_key": "name", "join_type": "left"}
    saved = client.post(f"{endpoint}/save-join-version", headers=headers("a"), json={
        **join, "input_workflow_id": cleaning["id"],
    })
    assert saved.status_code == 200, saved.text
    version = saved.json()["workflow"]
    assert version["join_template"]["input_workflow"]["id"] == cleaning["id"]
    new_endpoint = f"/desktop/reusable-workflows/{version['id']}"
    assert client.post(f"{new_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"/desktop/reusable-workflows/{cleaning['id']}/archive", headers=headers("a"), json={"archive": True, "confirm": True}).status_code == 200
    review = client.post(f"{new_endpoint}/review", headers=headers("a"), json={"source_path": left, "join": join})
    assert review.status_code == 200, review.text
    assert review.json()["join_input_previews"][0]["after"] == [["alice", "9", "West"]]
    assert review.json()["after"] == [["alice", "001", "alice", "9", "West"]]
    run = client.post(f"{new_endpoint}/run", headers=headers("a"), json={"review_token": review.json()["review_token"], "confirm": True})
    assert run.status_code == 200, run.text
    assert any(step.get("input_index") == 2 for step in run.json()["run"]["steps"])
    content = desktop_vault.read_bytes(Path(run.json()["run"]["output_path"]))
    assert b"alice,001,alice,9,West" in content


def test_join_input_cleaning_can_rename_join_key(desktop):
    client, headers, upload = desktop
    _, main_normalized = upload("a", "main.csv", b"name,id\nAlice,001\n")
    _, right_normalized = upload("a", "right_sample.csv", b"name,id\n Alice ,9\n")
    base = create_workflow(client, headers("a"), main_normalized).json()["workflow"]
    cleaning = create_workflow(client, headers("a"), right_normalized).json()["workflow"]
    saved_clean = client.post(f"/desktop/reusable-workflows/{cleaning['id']}/save-transform-version", headers=headers("a"), json={
        "step": {"action": "rename", "column": "name", "params": {"new_name": "account"}},
    })
    assert saved_clean.status_code == 200, saved_clean.text
    clean_id = saved_clean.json()["workflow"]["id"]
    assert client.post(f"/desktop/reusable-workflows/{clean_id}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    right, _ = upload("a", "right.csv", b"name,id\n Alice ,9\n")
    left, _ = upload("a", "left.csv", b"name,id\nAlice,001\n")
    join = {"source_path": right, "left_key": "name", "right_key": "account", "join_type": "left"}
    saved = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json={
        **join, "input_workflow_id": clean_id,
    })
    assert saved.status_code == 200, saved.text
    workflow_id = saved.json()["workflow"]["id"]
    endpoint = f"/desktop/reusable-workflows/{workflow_id}"
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": left, "join": join})
    assert review.status_code == 200, review.text
    assert review.json()["output_columns"] == ["name", "id", "right.account", "right.id"]
    quality = client.post(f"{endpoint}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "not_empty", "column": "right.account"}],
    })
    assert quality.status_code == 200, quality.text


def _case_file(kind, content, sheet=None):
    return {"format": kind, "content": base64.b64encode(content).decode("ascii"), "sheet_name": sheet}


def test_synthetic_cases_are_encrypted_reusable_optional_and_account_scoped(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"
    body = {"name": "Synthetic names", "confirm_synthetic": True,
            "input_file": _case_file("csv", b"name,id\n Alice ,001\n Alice ,001\n"),
            "expected_file": _case_file("csv", b"name,id\nalice,001\n")}
    assert client.post(f"{endpoint}/test-cases", headers=headers("a"), json={**body, "confirm_synthetic": False}).status_code == 400
    for content in ("%%%", "A" * (700 * 1024)):
        invalid = {**body, "input_file": {"format": "csv", "content": content}}
        assert client.post(f"{endpoint}/test-cases", headers=headers("a"), json=invalid).status_code == 400
    saved = client.post(f"{endpoint}/test-cases", headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    case_id = saved.json()["test_case"]["id"]
    assert "content" not in saved.text
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{case_id}.json"
        assert not path.exists() and desktop_vault.encrypted_path(path).exists()
        assert b"Alice" not in desktop_vault.encrypted_path(path).read_bytes()
    run = client.post(f"{endpoint}/test-cases/{case_id}/run", headers=headers("a"))
    assert run.status_code == 200 and run.json()["passed"]
    assert "Alice" not in run.text and "alice" not in run.text
    assert client.get(f"{endpoint}/test-cases", headers=headers("b")).status_code == 404
    assert client.post(f"{endpoint}/test-cases/{case_id}/run", headers=headers("b")).status_code == 404
    assert not any(item.get("id") == case_id for item in client.get("/recipes", headers=headers("a")).json()["recipes"])
    other_family = create_workflow(client, headers("a"), normalized).json()["workflow"]["id"]
    assert client.post(f"/desktop/reusable-workflows/{other_family}/test-cases/{case_id}/run", headers=headers("a")).status_code == 404
    mapped = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={
        **body, "name": "Mapped input", "input_file": _case_file("csv", b"Full Name,id\n Alice ,001\n"),
        "column_mapping": {"name": "Full Name"},
    })
    assert mapped.status_code == 200, mapped.text
    mapped_id = mapped.json()["test_case"]["id"]
    mapped_result = client.post(f"{endpoint}/test-cases/{mapped_id}/run", headers=headers("a"))
    assert mapped_result.status_code == 200 and mapped_result.json()["passed"], mapped_result.text
    assert client.delete(f"{endpoint}/test-cases/{mapped_id}", headers=headers("a")).status_code == 200

    draft = client.post(f"{endpoint}/save-transform-version", headers=headers("a"), json={
        "step": {"action": "replace_values", "column": "name", "params": {"find": "alice", "replace": "bob"}},
    }).json()["workflow"]
    draft_endpoint = f"/desktop/reusable-workflows/{draft['id']}"
    assert client.get(f"{draft_endpoint}/test-cases", headers=headers("a")).json()["test_cases"][0]["id"] == case_id
    failed = client.post(f"{draft_endpoint}/test-cases/{case_id}/run", headers=headers("a"))
    assert failed.status_code == 200 and not failed.json()["passed"]
    assert failed.json()["checks"][0]["sample_cells"] == [{"row": 2, "column": 1}]
    assert "bob" not in failed.text and "alice" not in failed.text
    workflows = client.get("/desktop/reusable-workflows", headers=headers("a")).json()["workflows"]
    assert next(item for item in workflows if item["id"] == draft["id"])["status"] == "draft"
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []
    assert client.delete(f"{draft_endpoint}/test-cases/{case_id}", headers=headers("a")).status_code == 200
    assert client.get(f"{endpoint}/test-cases", headers=headers("a")).json()["test_cases"] == []


def test_synthetic_cases_check_saved_join_and_quality_expectation(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    base_endpoint = f"/desktop/reusable-workflows/{base['id']}"
    joined = client.post(f"{base_endpoint}/save-join-version", headers=headers("a"), json={
        "source_path": right, "left_key": "id", "right_key": "id", "join_type": "left",
    }).json()["workflow"]
    joined_endpoint = f"/desktop/reusable-workflows/{joined['id']}"
    assert client.post(f"{joined_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    quality = client.post(f"{joined_endpoint}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "not_empty", "column": "right.region"}],
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{quality['id']}"
    body = {"name": "Missing region", "confirm_synthetic": True, "expected_blocked": True,
            "input_file": _case_file("csv", b"name,id\nAlice,002\n"),
            "join_inputs": [_case_file("csv", b"id,region\n001,West\n")],
            "expected_file": _case_file("csv", b"name,id,right.id,right.region\nalice,002,,\n")}
    saved = client.post(f"{endpoint}/test-cases", headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    case_id = saved.json()["test_case"]["id"]
    result = client.post(f"{endpoint}/test-cases/{case_id}/run", headers=headers("a"))
    assert result.status_code == 200 and result.json()["passed"], result.text
    assert result.json()["quality_blocked"] and result.json()["expected_blocked"]
    assert client.post(f"{endpoint}/test-cases", headers=headers("a"), json={**body, "join_inputs": []}).status_code == 400
    incompatible = client.post(f"{base_endpoint}/test-cases/{case_id}/run", headers=headers("a"))
    assert incompatible.status_code == 200 and not incompatible.json()["passed"]
    assert "different number" in incompatible.json()["error"]
    mismatch = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={**body, "expected_blocked": False})
    assert mismatch.status_code == 200, mismatch.text
    result = client.post(f"{endpoint}/test-cases/{mismatch.json()['test_case']['id']}/run", headers=headers("a"))
    assert result.status_code == 200 and not result.json()["passed"]
    assert result.json()["quality_blocked"] and not result.json()["expected_blocked"]


def test_synthetic_workbook_case_checks_additional_sheets_and_formulas(desktop, monkeypatch):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{base['id']}"

    def workbook(expected):
        book = Workbook()
        book.active.title = "Main"
        book.active.append(["name", "id"])
        book.active.append(["alice" if expected else "Alice", "='Other'!B2" if expected else "='Other'!B3"])
        other = book.create_sheet("Other")
        other.append(["name", "amount"])
        if not expected:
            other.append(["first", 3])
        other.append(["second", 7])
        stream = io.BytesIO()
        book.save(stream)
        book.close()
        return stream.getvalue()

    raw = workbook(False)
    sample, _ = upload("a", "example.xlsx", raw)
    saved = client.post(f"{endpoint}/save-sheet-version", headers=headers("a"), json={
        "source_path": sample, "sheet_name": "Other",
        "step": {"action": "delete_row", "column": None, "params": {"row": 2}},
    })
    assert saved.status_code == 200, saved.text
    draft_endpoint = f"/desktop/reusable-workflows/{saved.json()['workflow']['id']}"
    body = {"name": "Multi-sheet example", "confirm_synthetic": True,
            "input_file": _case_file("xlsx", raw, "Main"),
            "expected_file": _case_file("xlsx", workbook(True), "Main")}
    created = client.post(f"{draft_endpoint}/test-cases", headers=headers("a"), json=body)
    assert created.status_code == 200, created.text
    case_id = created.json()["test_case"]["id"]
    result = client.post(f"{draft_endpoint}/test-cases/{case_id}/run", headers=headers("a"))
    assert result.status_code == 200 and result.json()["passed"], result.text
    assert [item["table"] for item in result.json()["checks"]] == ["Main", "Other"]
    assert client.post(f"{draft_endpoint}/test-cases", headers=headers("a"), json={
        **body, "expected_file": _case_file("xlsx", workbook(True), "Other"),
    }).status_code == 400
    monkeypatch.setattr(main.workflow_test_cases, "MAX_CELLS", 12)
    assert client.post(f"{draft_endpoint}/test-cases", headers=headers("a"), json=body).status_code == 400
    limited = client.post(f"{draft_endpoint}/test-cases/{case_id}/run", headers=headers("a"))
    assert limited.status_code == 200 and not limited.json()["passed"]
    assert "cell limit" in limited.json()["error"]


def test_synthetic_csv_case_compares_serialized_blank_cells(desktop):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    saved = client.post(f"/desktop/reusable-workflows/{base['id']}/save-structural-version", headers=headers("a"), json={
        "step": {"action": "insert_row", "column": None, "params": {"row": 2}},
    }).json()["workflow"]
    endpoint = f"/desktop/reusable-workflows/{saved['id']}"
    case = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={
        "name": "Blank inserted row", "confirm_synthetic": True,
        "input_file": _case_file("csv", b"name,id\nAlice,001\n"),
        "expected_file": _case_file("csv", b"name,id\n,\nalice,001\n"),
    })
    assert case.status_code == 200, case.text
    result = client.post(f"{endpoint}/test-cases/{case.json()['test_case']['id']}/run", headers=headers("a"))
    assert result.status_code == 200 and result.json()["passed"], result.text


def test_synthetic_case_uses_input_cleaning_and_post_join_steps(desktop):
    client, headers, upload = desktop
    _, main_normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    _, right_normalized = upload("a", "right_sample.csv", b"name,id,region\nAlice,9,West\n")
    base = create_workflow(client, headers("a"), main_normalized).json()["workflow"]
    cleaning = create_workflow(client, headers("a"), right_normalized).json()["workflow"]
    right_bytes = b"name,id,region\n ALICE ,9,West\nBOB,8,West\n"
    right, _ = upload("a", "right.csv", right_bytes)
    join = {"source_path": right, "left_key": "name", "right_key": "name", "join_type": "left"}
    joined_response = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json={
        **join, "input_workflow_id": cleaning["id"],
    })
    assert joined_response.status_code == 200, joined_response.text
    joined_endpoint = f"/desktop/reusable-workflows/{joined_response.json()['workflow']['id']}"
    assert client.post(f"{joined_endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    grouped = client.post(f"{joined_endpoint}/save-transform-version", headers=headers("a"), json={
        "stage": "after_joins",
        "step": {"action": "group_summarize", "column": "right.region",
                 "params": {"aggregations": [{"function": "count", "new_name": "Rows"}]}},
    })
    assert grouped.status_code == 200, grouped.text
    endpoint = f"/desktop/reusable-workflows/{grouped.json()['workflow']['id']}"
    left_bytes = b"name,id\nAlice,001\nBob,002\n"
    created = client.post(f"{endpoint}/test-cases", headers=headers("a"), json={
        "name": "Joined groups", "confirm_synthetic": True,
        "input_file": _case_file("csv", left_bytes), "join_inputs": [_case_file("csv", right_bytes)],
        "expected_file": _case_file("csv", b"right.region,Rows\nWest,2\n"),
    })
    assert created.status_code == 200, created.text
    result = client.post(f"{endpoint}/test-cases/{created.json()['test_case']['id']}/run", headers=headers("a"))
    assert result.status_code == 200 and result.json()["passed"], result.text
    assert client.post(f"{endpoint}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    left, _ = upload("a", "left.csv", left_bytes)
    review = client.post(f"{endpoint}/review", headers=headers("a"), json={"source_path": left, "join": join})
    assert review.status_code == 200 and review.json()["after"] == [["West", "2"]], review.text


def _make_automatic_schedule_due(schedule):
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{schedule['id']}.json"
        record = main._read_record(path)
        record.update(schedule)
        record.pop("folder_pending", None)
        record["next_due"] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
        main._write_record(path, record)


def test_due_schedules_share_checks_when_folder_has_backlog(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "fair-inputs"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    common = {"workflow_id": workflow["id"], "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
              "interval_days": 1, "confirm": True}
    first = client.post(endpoint, headers=headers("a"), json={**common, "inputs": [{
        "kind": "folder", "path": str(folder), "sample_path": sample,
        "folder_identity": main.workflow_schedule_files.folder_identity(str(folder)),
    }]}).json()["schedule"]
    second = client.post(endpoint, headers=headers("a"), json={**common, "inputs": [{"kind": "vault", "path": sample}]}).json()["schedule"]
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()
    for name in ("a.csv", "b.csv"):
        path = folder / name
        path.write_bytes(b"name,id\nAlice,001\n")
        os.utime(path, (old, old))
    _make_automatic_schedule_due(first)
    _make_automatic_schedule_due(second)
    one = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    two = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert {one["id"], two["id"]} == {first["id"], second["id"]}


def test_folder_waiting_file_does_not_block_ready_file(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "waiting-inputs"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder), "sample_path": sample,
        "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    earlier = folder / "a.csv"
    earlier.write_bytes(b"name,id\nAlice,001\n")
    ready = folder / "b.csv"
    ready.write_bytes(b"name,id\nBob,002\n")
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()
    os.utime(ready, (old, old))
    _make_automatic_schedule_due(saved.json()["schedule"])
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["last_result"]["status"] == "completed" and result["last_result"]["input_name"] == "b.csv"
    waiting = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert waiting["last_result"]["status"] == "waiting"
    os.utime(earlier, (old, old))
    wrapped = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert wrapped["last_result"]["status"] == "completed" and wrapped["last_result"]["input_name"] == "a.csv"


def test_automatic_change_report_keeps_output_and_private_baseline(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\nBob,002\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "incremental-inputs"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder), "sample_path": sample,
        "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "incremental_key": "id", "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    source = folder / "data.csv"
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()
    source.write_bytes(b"name,id\nAlice,001\nBob,002\n")
    os.utime(source, (old, old))
    _make_automatic_schedule_due(schedule)
    first = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert first["last_result"]["change_report"]["counts"]["added_rows"] == 2
    source.write_bytes(b"name,id\nAlicia,001\nCarol,003\n")
    os.utime(source, (old, old))
    second = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert "incremental_ledger" not in second
    assert second["last_result"]["change_report"]["counts"] == {
        "added_rows": 1, "changed_rows": 1, "removed_rows": 1, "unchanged_rows": 0,
    }
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        run = main._read_record(main.HISTORY_DIR / f"{second['last_result']['run_id']}.json")
        assert run["change_report"] == second["last_result"]["change_report"]
        _, table = main._reusable_workflow_input(
            run["output_path"], {"id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}, roots=(main.OUTPUTS_DIR,),
        )
        assert len(table.rows) == 2
        record = main._read_record(main.RECIPES_DIR / f"{schedule['id']}.json")
        assert "Alice" not in json.dumps(record["incremental_ledger"])
        baseline = record["incremental_ledger"]
        record["state"] = "running"
        record["folder_inflight"] = {"key": "data", "signature": record["folder_ledger"]["data"],
                                     "name": "data.csv", "run_id": run["id"], "recovery_protocol": 1}
        main._write_record(main.RECIPES_DIR / f"{schedule['id']}.json", record)
    interrupted = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert interrupted["state"] == "paused" and interrupted["last_result"]["status"] == "interrupted"
    assert client.post(f"{endpoint}/{schedule['id']}/mark-processed", headers=headers("a"), json={"confirm": True}).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert main._read_record(main.RECIPES_DIR / f"{schedule['id']}.json")["incremental_ledger"] == baseline
    denied = client.get(endpoint, headers=headers("b"))
    assert all(item["id"] != schedule["id"] for item in denied.json()["schedules"])


def test_automatic_change_report_pauses_on_duplicate_keys(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "bad-incremental-inputs"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder), "sample_path": sample,
        "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "incremental_key": "id", "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    source = folder / "data.csv"
    source.write_bytes(b"name,id\nAlice,001\nBob,001\n")
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()
    os.utime(source, (old, old))
    _make_automatic_schedule_due(saved.json()["schedule"])
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["state"] == "paused"
    assert result["last_result"]["status"] == "change_report_failed"
    assert result["last_result"]["run_id"]
    assert "unique, nonempty" in result["last_result"]["message"]
    mark = client.post(f"{endpoint}/{result['id']}/mark-processed", headers=headers("a"), json={"confirm": True})
    assert mark.status_code == 409


def test_change_report_failure_preserves_baseline_and_stops_delivery(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\nBob,002\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    source = tmp_path / "source.csv"
    source.write_bytes(b"name,id\nAlice,001\nBob,002\n")
    delivery = tmp_path / "delivery"
    delivery.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "local", "path": str(source)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "incremental_key": "id", "output_folder": str(delivery),
        "output_folder_identity": main.workflow_schedule_files.folder_identity(str(delivery)), "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    first = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert first["last_result"]["change_report"]["counts"]["added_rows"] == 2
    assert len(list(delivery.iterdir())) == 1
    source.write_bytes(b"name,id\nAlice,001\nBob,001\n")
    _make_automatic_schedule_due(first)
    failed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert failed["state"] == "paused" and failed["last_result"]["status"] == "change_report_failed"
    assert len(list(delivery.iterdir())) == 1
    source.write_bytes(b"name,id\nAlicia,001\nCarol,003\n")
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    retried = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert retried["last_result"]["change_report"]["counts"] == {
        "added_rows": 1, "changed_rows": 1, "removed_rows": 1, "unchanged_rows": 0,
    }
    assert len(list(delivery.iterdir())) == 2


def test_automatic_change_report_uses_selected_workbook_sheet(desktop, tmp_path):
    client, headers, upload = desktop

    def workbook_bytes(name):
        book = Workbook()
        book.active.title = "Other"
        book.active.append(["unused"])
        sheet = book.create_sheet("Data")
        sheet.append(["id", "name"])
        sheet.append(["1", name])
        stream = io.BytesIO()
        book.save(stream)
        book.close()
        return stream.getvalue()

    data = workbook_bytes("Alice")
    source, normalized = upload("a", "initial.xlsx", data)
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.write_encrypted_bytes(Path(normalized).with_suffix(".json"),
                                            json.dumps({"source_path": source, "source_kind": "xlsx"}).encode())
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Workbook report", "source_path": normalized, "sheet_name": "Data", "steps": [],
    })
    assert saved.status_code == 200, saved.text
    workflow_id = saved.json()["workflow"]["id"]
    assert client.post(f"/desktop/reusable-workflows/{workflow_id}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    local = tmp_path / "input.xlsx"
    local.write_bytes(data)
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    created = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow_id, "inputs": [{"kind": "local", "path": str(local), "sheet_name": "Data"}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "incremental_key": "id", "confirm": True,
    })
    assert created.status_code == 200, created.text
    _make_automatic_schedule_due(created.json()["schedule"])
    first = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert first["last_result"]["change_report"]["counts"]["added_rows"] == 1
    local.write_bytes(workbook_bytes("Alicia"))
    _make_automatic_schedule_due(first)
    second = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert second["last_result"]["change_report"]["counts"]["changed_rows"] == 1


def test_automatic_calendar_preview_and_catch_up(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    calendar = {"timezone": "America/New_York", "start_date": "2020-01-01", "time": "09:00",
                "kind": "weekly", "weekdays": [0, 1, 2, 3, 4]}
    preview = client.post(f"{endpoint}/calendar-preview", headers=headers("a"), json={"calendar": calendar})
    assert preview.status_code == 200 and len(preview.json()["upcoming"]) == 5
    assert all(datetime.fromisoformat(value).hour == 9 for value in preview.json()["upcoming"])
    assert client.post(f"{endpoint}/calendar-preview", headers=headers("a"), json={
        "calendar": {**calendar, "timezone": "invalid/zone"},
    }).status_code == 400
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": datetime.now(timezone.utc).isoformat(), "interval_days": 7,
        "calendar": calendar, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    assert schedule["calendar"] == calendar
    _make_automatic_schedule_due(schedule)
    completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert completed["last_result"]["status"] == "completed"
    assert datetime.fromisoformat(completed["next_due"]) > datetime.now(timezone.utc)
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None


def test_automatic_schedule_is_opt_in_owned_and_catches_up_once(desktop, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
            "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "interval_days": 7, "confirm": True}
    assert client.post(endpoint, headers=headers("a"), json={**body, "confirm": False}).status_code == 400
    saved = client.post(endpoint, headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    schedule_id = schedule["id"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert desktop_vault.encrypted_path(main.RECIPES_DIR / f"{schedule_id}.json").exists()
    assert client.get(endpoint, headers=headers("b")).json()["schedules"] == []
    assert client.get(f"/recipes/{schedule_id}", headers=headers("a")).status_code == 404
    assert client.post(f"{endpoint}/{schedule_id}/pause", headers=headers("b")).status_code == 404
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None
    _make_automatic_schedule_due(schedule)
    started = []
    write_record = main._write_record
    def capture_started(path, record):
        if record.get("type") == "reusable_workflow_run" and record.get("status") == "running":
            started.append(record.get("automatic_schedule_id"))
        return write_record(path, record)
    monkeypatch.setattr(main, "_write_record", capture_started)
    result = client.post(f"{endpoint}/tick", headers=headers("a"))
    assert result.status_code == 200, result.text
    completed = result.json()["schedule"]
    assert completed["state"] == "active" and completed["last_result"]["status"] == "completed"
    assert started == [schedule_id]
    assert datetime.fromisoformat(completed["next_due"]) > datetime.now(timezone.utc)
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    assert len(history) == 1 and history[0]["automatic_schedule_id"] == schedule_id
    assert client.post(f"{endpoint}/{schedule_id}/pause", headers=headers("a")).json()["schedule"]["state"] == "paused"
    archive = f"/desktop/reusable-workflows/{workflow['id']}/archive"
    assert client.post(archive, headers=headers("a"), json={"archive": True, "confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/{schedule_id}/resume", headers=headers("a")).status_code == 409
    assert client.post(archive, headers=headers("a"), json={"archive": False, "confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/{schedule_id}/resume", headers=headers("a")).json()["schedule"]["state"] == "active"
    assert client.post(f"{endpoint}/{schedule_id}/remove", headers=headers("a")).status_code == 200


def test_automatic_freshness_alerts_check_local_files_without_running(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    source = tmp_path / "scheduled.csv"
    source.write_bytes(b"name,id\nAlice,001\n")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": workflow["id"], "inputs": [{"kind": "local", "path": str(source)}],
            "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "interval_days": 1, "freshness_hours": 1, "confirm": True}
    for invalid in (0, 8761):
        assert client.post(endpoint, headers=headers("a"), json={**body, "freshness_hours": invalid}).status_code == 400
    for invalid in (True, 1.5):
        assert client.post(endpoint, headers=headers("a"), json={**body, "freshness_hours": invalid}).status_code == 422
    saved = client.post(endpoint, headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    notify = f"{endpoint}/{schedule['id']}"
    assert not schedule.get("windows_notifications")
    assert client.post(f"{notify}/enable-notifications", headers=headers("a")).status_code == 400
    assert client.post(f"{notify}/enable-notifications", headers=headers("b"), json={"confirm": True}).status_code == 404
    enabled = client.post(f"{notify}/enable-notifications", headers=headers("a"), json={"confirm": True})
    assert enabled.json()["schedule"]["windows_notifications"] is True
    disabled = client.post(f"{notify}/disable-notifications", headers=headers("a"))
    assert "windows_notifications" not in disabled.json()["schedule"]
    assert client.post(f"{notify}/enable-notifications", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/tick", headers=headers("b")).json()["schedule"] is None
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None
    old = datetime.now().timestamp() - 7200
    os.utime(source, (old, old))
    warning = client.post(f"{endpoint}/tick", headers=headers("a")).json()
    assert warning["freshness_event"] == "warning"
    assert warning["schedule"]["windows_notifications"] is True
    assert warning["schedule"]["freshness_alert"]["issues"] == [{"input": 1, "status": "stale"}]
    assert warning["schedule"]["last_result"] is None
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None
    now = datetime.now().timestamp()
    os.utime(source, (now, now))
    resolved = client.post(f"{endpoint}/tick", headers=headers("a")).json()
    assert resolved["freshness_event"] == "resolved"
    assert "freshness_alert" not in resolved["schedule"]
    future = now + 3600
    os.utime(source, (future, future))
    warning = client.post(f"{endpoint}/tick", headers=headers("a")).json()
    assert warning["schedule"]["freshness_alert"]["issues"] == [{"input": 1, "status": "future_timestamp"}]
    source.unlink()
    warning = client.post(f"{endpoint}/tick", headers=headers("a")).json()
    assert warning["schedule"]["freshness_alert"]["issues"] == [{"input": 1, "status": "unavailable"}]
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []
    assert client.post(f"{endpoint}/{schedule['id']}/pause", headers=headers("a")).status_code == 200
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None


def test_automatic_freshness_alerts_check_empty_and_changed_folder(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "input"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder),
        "sample_path": sample, "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "freshness_hours": 2, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    warning = client.post(f"{endpoint}/tick", headers=headers("a")).json()
    assert warning["schedule"]["freshness_alert"]["issues"] == [{"input": 1, "status": "empty"}]
    (folder / "new.csv").write_bytes(b"name,id\nAlice,001\n")
    resolved = client.post(f"{endpoint}/tick", headers=headers("a")).json()
    assert resolved["freshness_event"] == "resolved"
    assert "freshness_alert" not in resolved["schedule"]


def test_automatic_reconciliation_requires_review_and_detects_stale_preview(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\nBob,002\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    source = tmp_path / "scheduled.csv"
    source.write_bytes(b"name,id\nAlice,001\nBob,002\n")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "local", "path": str(source)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    first = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    ledger = f"{endpoint}/{schedule['id']}/ledger"
    body = {"scope": "global", "key": "id", "run_id": first["last_result"]["run_id"]}
    assert client.post(f"{ledger}/preview", headers=headers("b"), json=body).status_code == 404
    preview = client.post(f"{ledger}/preview", headers=headers("a"), json=body)
    assert preview.status_code == 200, preview.text
    assert preview.json()["counts"]["added_rows"] == 2
    assert client.post(f"{ledger}/commit", headers=headers("a"), json={"token": preview.json()["token"]}).status_code == 400
    assert client.post(f"{ledger}/commit", headers=headers("b"), json={"token": preview.json()["token"], "confirm": True}).status_code == 404
    commit = client.post(f"{ledger}/commit", headers=headers("a"), json={"token": preview.json()["token"], "confirm": True})
    assert commit.status_code == 200, commit.text
    assert "reconciliation_ledger" not in commit.json()["schedule"]
    assert "Alice" not in json.dumps(commit.json())
    assert client.post(f"{ledger}/commit", headers=headers("a"), json={"token": preview.json()["token"], "confirm": True}).status_code == 409
    source.write_bytes(b"name,id\nALICIA,001\nCarol,003\n")
    _make_automatic_schedule_due(commit.json()["schedule"])
    second = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    changed = client.post(f"{ledger}/preview", headers=headers("a"), json={**body, "run_id": second["last_result"]["run_id"]})
    assert changed.status_code == 200, changed.text
    assert changed.json()["counts"] == {"added_rows": 1, "removed_rows": 1, "changed_rows": 1, "unchanged_rows": 0}
    run_id = second["last_result"]["run_id"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        output = main.OUTPUTS_DIR / f"{run_id}.csv"
        original = desktop_vault.read_bytes(output)
        desktop_vault.write_encrypted_bytes(output, b"name,id\nforged,001\n")
    assert client.post(f"{ledger}/commit", headers=headers("a"), json={"token": changed.json()["token"], "confirm": True}).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.write_encrypted_bytes(output, original)
    another = client.post(f"{ledger}/preview", headers=headers("a"), json={**body, "run_id": second["last_result"]["run_id"]})
    assert client.post(f"{ledger}/commit", headers=headers("a"), json={"token": changed.json()["token"], "confirm": True}).status_code == 200
    assert client.post(f"{ledger}/commit", headers=headers("a"), json={"token": another.json()["token"], "confirm": True}).status_code == 409
    remove = client.post(f"{ledger}/preview", headers=headers("a"), json={
        "scope": "global", "key": "id", "remove_file": "single input",
    })
    assert remove.json()["counts"]["removed_rows"] == 2
    assert client.post(f"{ledger}/commit", headers=headers("a"), json={"token": remove.json()["token"], "confirm": True}).status_code == 200
    assert source.read_bytes() == b"name,id\nALICIA,001\nCarol,003\n"


def test_reconciliation_global_and_per_file_key_boundaries():
    from fbroom import strict_workflow, workflow_reconciliation
    import pytest

    table = strict_workflow.read_csv(b"id,value\n1,one\n")
    ledger, _ = workflow_reconciliation.preview(None, "global", "id", "first", table)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="another ledger input"):
        workflow_reconciliation.preview(ledger, "global", "id", "second", table)
    separate, _ = workflow_reconciliation.preview(None, "file", "id", "first", table)
    separate, _ = workflow_reconciliation.preview(separate, "file", "id", "second", table)
    assert len(separate["files"]) == 2
    duplicate = strict_workflow.read_csv(b"id,value\n1,one\n1,two\n")
    with pytest.raises(strict_workflow.WorkflowValidationError, match="unique, nonempty"):
        workflow_reconciliation.preview(separate, "file", "id", "first", duplicate)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="cannot be changed"):
        workflow_reconciliation.preview(separate, "global", "id", "first", table)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="columns changed"):
        workflow_reconciliation.preview(separate, "file", "id", "first", strict_workflow.read_csv(b"id,other\n1,x\n"))
    oversized = strict_workflow.WorkflowTable(["id", "value"], [[str(index), "x"] for index in range(10001)])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="10,000 rows"):
        workflow_reconciliation.preview(None, "file", "id", "large", oversized)


def test_automatic_sqlite_reads_live_wal_without_changing_database(desktop, tmp_path):
    import sqlite3
    import hashlib

    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    database = tmp_path / "live.sqlite"
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        connection.execute('CREATE TABLE "sales" (name TEXT, id TEXT)')
        connection.execute('CREATE VIEW "view_sales" AS SELECT * FROM sales')
        connection.execute('INSERT INTO sales VALUES (?, ?)', ("Alice", "001"))
        connection.commit()
        original = hashlib.sha256(database.read_bytes()).hexdigest()
        endpoint = "/desktop/reusable-workflows/automatic-schedules"
        inspected = client.post(f"{endpoint}/inspect-sqlite", headers=headers("a"), json={"path": str(database)})
        assert inspected.status_code == 200 and inspected.json()["tables"] == ["sales"], inspected.text
        assert client.post(f"{endpoint}/inspect-sqlite", headers=headers("b"), json={"path": str(database)}).status_code == 200
        saved = client.post(endpoint, headers=headers("a"), json={
            "workflow_id": workflow["id"], "inputs": [{"kind": "sqlite", "path": str(database), "table_name": "sales"}],
            "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
        })
        assert saved.status_code == 200, saved.text
        connection.execute('INSERT INTO sales VALUES (?, ?)', ("Bob", "002"))
        connection.commit()
        _make_automatic_schedule_due(saved.json()["schedule"])
        completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
        assert completed["last_result"]["status"] == "completed", completed
        history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
        with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
            result = desktop_vault.read_bytes(Path(history[0]["output_path"]))
        assert b"alice,001" in result and b"bob,002" in result
        assert hashlib.sha256(database.read_bytes()).hexdigest() == original
        assert connection.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 2
    finally:
        connection.close()


def test_sqlite_table_rejects_views_blobs_and_missing_table(tmp_path):
    import sqlite3
    import pytest
    from fbroom import workflow_sqlite, workflow_schedule_files

    database = tmp_path / "input.db"
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE "safe""name" (id TEXT, value BLOB)')
        connection.execute('INSERT INTO "safe""name" VALUES (?, ?)', ("1", b"secret"))
        connection.execute('CREATE VIEW hidden AS SELECT * FROM "safe""name"')
    assert workflow_sqlite.list_tables(str(database)) == ['safe"name']
    with pytest.raises(workflow_schedule_files.ScheduleFileError, match="BLOB"):
        workflow_sqlite.snapshot(str(database), 'safe"name')
    with pytest.raises(workflow_schedule_files.ScheduleFileError, match="unavailable"):
        workflow_sqlite.snapshot(str(database), "hidden")


def test_sqlite_database_size_boundary(tmp_path):
    import sqlite3
    import pytest
    from fbroom import workflow_sqlite, workflow_schedule_files

    database = tmp_path / "boundary.sqlite"
    try:
        connection = sqlite3.connect(database)
        try:
            connection.execute("CREATE TABLE sample (id TEXT)")
            connection.execute("INSERT INTO sample VALUES ('1')")
            connection.commit()
        finally:
            connection.close()
        with database.open("r+b") as file:
            file.truncate(100 * 1024 * 1024)
        assert database.stat().st_size == 100 * 1024 * 1024
        assert workflow_sqlite.snapshot(str(database), "sample") == b"id\n1\n"
        with database.open("r+b") as file:
            file.truncate(100 * 1024 * 1024 + 1)
        with pytest.raises(workflow_schedule_files.ScheduleFileError, match="exceeds 100 MiB"):
            workflow_sqlite.snapshot(str(database), "sample")
    finally:
        database.unlink(missing_ok=True)


def test_sqlite_snapshot_is_consistent_during_wal_write(tmp_path, monkeypatch):
    import sqlite3
    from fbroom import workflow_sqlite

    database = tmp_path / "concurrent.sqlite"
    writer = sqlite3.connect(database)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE sample (id TEXT)")
        writer.execute("INSERT INTO sample VALUES ('1')")
        writer.commit()
        list_tables = workflow_sqlite._tables

        def commit_during_read(connection):
            writer.execute("INSERT INTO sample VALUES ('2')")
            writer.commit()
            return list_tables(connection)

        monkeypatch.setattr(workflow_sqlite, "_tables", commit_during_read)
        assert workflow_sqlite.snapshot(str(database), "sample") == b"id\n1\n"
        monkeypatch.setattr(workflow_sqlite, "_tables", list_tables)
        assert workflow_sqlite.snapshot(str(database), "sample") == b"id\n1\n2\n"
    finally:
        writer.close()


def test_automatic_folder_join_detects_sqlite_table_changes(desktop, tmp_path):
    import sqlite3

    client, headers, upload = desktop
    main_sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    right_sample, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    joined = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json={
        "source_path": right_sample, "left_key": "id", "right_key": "id", "join_type": "left",
    }).json()["workflow"]
    assert client.post(f"/desktop/reusable-workflows/{joined['id']}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    folder = tmp_path / "input"
    folder.mkdir()
    source = folder / "sales.csv"
    source.write_bytes(b"name,id\nAlice,001\n")
    old = datetime.now().timestamp() - 120
    os.utime(source, (old, old))
    database = tmp_path / "regions.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE regions (id TEXT, region TEXT)")
        connection.execute("INSERT INTO regions VALUES ('001', 'West')")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": joined["id"], "inputs": [
            {"kind": "folder", "path": str(folder), "sample_path": main_sample,
             "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))},
            {"kind": "sqlite", "path": str(database), "table_name": "regions"},
        ], "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    _make_automatic_schedule_due(saved.json()["schedule"])
    first = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert first["last_result"]["status"] == "completed", first
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE regions SET region='East'")
    second = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert second["last_result"]["status"] == "completed", second
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert b"East" in desktop_vault.read_bytes(Path(history[0]["output_path"]))
    assert source.read_bytes() == b"name,id\nAlice,001\n"


def test_automatic_local_inputs_stop_on_schema_or_quality_and_deliver(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    draft = client.post(f"/desktop/reusable-workflows/{base['id']}/save-quality-version", headers=headers("a"), json={
        "rules": [{"type": "not_empty", "column": "id"}],
    }).json()["workflow"]
    assert client.post(f"/desktop/reusable-workflows/{draft['id']}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source = tmp_path / "scheduled.csv"
    source.write_bytes(b"name,id\nAlice,001\n")
    folder = tmp_path / "delivery"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": draft["id"], "inputs": [{"kind": "local", "path": str(source)}],
            "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "interval_days": 1, "output_folder": str(folder), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(folder)), "confirm": True}
    saved = client.post(endpoint, headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    source.write_bytes(b"name,id,unexpected\nAlice,001,x\n")
    changed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert changed["state"] == "paused" and "columns changed" in changed["last_result"]["message"]
    assert not list(folder.iterdir())
    review = client.post(f"{endpoint}/{schedule['id']}/schema-review", headers=headers("a"))
    assert review.status_code == 200, review.text
    approved = client.post(f"{endpoint}/{schedule['id']}/schema-approve", headers=headers("a"), json={
        "review_token": review.json()["review_token"],
        "column_mapping": {"name": "name", "id": "id"},
        "allow_extra_columns": True, "confirm": True,
    })
    assert approved.status_code == 200, approved.text
    source.write_bytes(b"name,id,unexpected\nAlice,,x\n")
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    blocked = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert blocked["state"] == "paused" and blocked["last_result"]["status"] == "blocked"
    assert not list(folder.iterdir())
    source.write_bytes(b"name,id,unexpected\nBob,002,x\n")
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert completed["state"] == "active" and completed["last_result"]["status"] == "completed"
    delivered = Path(completed["last_result"]["delivery_path"])
    assert delivered.parent == folder and delivered.read_bytes() == b"name,id,unexpected\nbob,002,x\n"


def test_automatic_large_csv_is_opt_in_and_keeps_output_bounded(desktop, tmp_path, monkeypatch):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"kind,value\nkeep,ok\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Large filtered CSV", "source_path": normalized,
        "steps": [{"action": "delete_rows_where", "column": "kind", "params": {"equals": "drop"}}],
    })
    assert saved.status_code == 200, saved.text
    workflow_id = saved.json()["workflow"]["id"]
    assert client.post(f"/desktop/reusable-workflows/{workflow_id}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source = tmp_path / "large.csv"
    row = b"drop," + b"x" * 100_000 + b"\n"
    with source.open("wb") as file:
        file.write(b"kind,value\nkeep,ok\n")
        for _ in range(211):
            file.write(row)
    assert source.stat().st_size > 20 * 1024 * 1024
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": workflow_id, "inputs": [{"kind": "local", "path": str(source)}],
            "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "interval_days": 1, "confirm": True}
    assert client.post(endpoint, headers=headers("a"), json=body).status_code == 400
    assert client.post(endpoint, headers=headers("b"), json={**body, "large_csv_inputs": True}).status_code == 404
    monkeypatch.setattr(
        main.workflow_large_inputs, "check_resources",
        lambda paths, input_size=0: main.workflow_large_inputs.ResourceLimits(
            main.workflow_large_inputs.MAX_INPUT_BYTES,
            main.workflow_large_inputs.MAX_OUTPUT_BYTES,
            main.workflow_large_inputs.WORKER_MEMORY_BYTES,
        ),
    )
    saved = client.post(endpoint, headers=headers("a"), json={**body, "large_csv_inputs": True})
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    result = client.post(f"{endpoint}/tick", headers=headers("a"))
    assert result.status_code == 200, result.text
    assert result.json()["schedule"]["last_result"]["status"] == "completed"
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    run = next(item for item in history if item.get("automatic_schedule_id") == schedule["id"])
    assert desktop_vault.read_bytes(Path(run["output_path"])) == b"kind,value\nkeep,ok\n"
    assert not Path(run["output_path"]).exists()
    assert desktop_vault.encrypted_path(Path(run["output_path"])).is_file()
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        snapshot = main.UPLOAD_DIR / run["input_name"]
        assert not snapshot.exists() and desktop_vault.encrypted_path(snapshot).is_file()
    other_history = client.get("/desktop/reusable-workflows/history", headers=headers("b")).json()["history"]
    assert not any(item.get("automatic_schedule_id") == schedule["id"] for item in other_history)

    folder = tmp_path / "input-folder"
    folder.mkdir()
    folder_file = source.rename(folder / source.name)
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp()
    os.utime(folder_file, (old, old))
    folder_body = {**body, "large_csv_inputs": True, "inputs": [{
        "kind": "folder", "path": str(folder), "sample_path": sample,
        "folder_identity": main.workflow_schedule_files.folder_identity(str(folder)),
    }]}
    saved_folder = client.post(endpoint, headers=headers("a"), json=folder_body)
    assert saved_folder.status_code == 200, saved_folder.text
    folder_schedule = saved_folder.json()["schedule"]
    _make_automatic_schedule_due(folder_schedule)
    result = client.post(f"{endpoint}/tick", headers=headers("a"))
    assert result.status_code == 200, result.text
    assert result.json()["schedule"]["last_result"]["status"] == "completed"

    with folder_file.open("wb") as file:
        file.write(b"kind,value\n")
        for _ in range(211):
            file.write(b"keep," + b"x" * 100_000 + b"\n")
    too_large_output = client.post(endpoint, headers=headers("a"), json={
        **body, "large_csv_inputs": True, "inputs": [{"kind": "local", "path": str(folder_file)}],
    })
    assert too_large_output.status_code == 400 and "current memory and storage budget" in too_large_output.text


def test_large_csv_boundaries_and_workflow_restrictions(tmp_path, monkeypatch):
    from fbroom import strict_workflow, workflow_large_inputs, workflow_schedule_files

    source = tmp_path / "boundary.csv"
    source.write_bytes(b"value\n" + b"x" * 32 + b"\n")
    monkeypatch.setattr(workflow_large_inputs, "MAX_INPUT_BYTES", 8)
    checked_sizes = []
    assert workflow_schedule_files.read_input(
        str(source), allow_large_csv=True, resource_check=checked_sizes.append,
    ) == b"value\n" + b"x" * 32 + b"\n"
    assert checked_sizes == [source.stat().st_size]

    def reject_size(_):
        raise strict_workflow.WorkflowValidationError("current device resource budget exceeded")

    with pytest.raises(workflow_schedule_files.ScheduleFileError, match="current device resource budget"):
        workflow_schedule_files.read_input(
            str(source), allow_large_csv=True, resource_check=reject_size,
        )
    source.unlink()
    workflow = {"steps": [], "join_template": {"left_key": "id"}}
    with pytest.raises(strict_workflow.WorkflowValidationError, match="no joins"):
        workflow_large_inputs.validate_workflow(workflow, [{"kind": "local"}])
    workflow = {"steps": [{"action": "replace_values", "params": {}}]}
    with pytest.raises(strict_workflow.WorkflowValidationError, match="only trim"):
        workflow_large_inputs.validate_workflow(workflow, [{"kind": "local"}])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="too many cells"):
        strict_workflow.read_csv(b"a,b\n1,2\n3,4\n", max_cells=3)
    table = strict_workflow.WorkflowTable(columns=["a"], rows=[["x" * 100]])
    monkeypatch.setattr(workflow_large_inputs, "MAX_OUTPUT_BYTES", 100)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="output exceeds"):
        workflow_large_inputs.validate_output(table)
    monkeypatch.setattr(workflow_large_inputs, "RESERVE_BYTES", 2**63)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="available memory"):
        workflow_large_inputs.check_resources([tmp_path])
    monkeypatch.setattr(workflow_large_inputs, "RESERVE_BYTES", 0)
    monkeypatch.setattr(workflow_large_inputs, "WORKER_MEMORY_BYTES", 0)
    monkeypatch.setattr(workflow_large_inputs, "MIN_AVAILABLE_DISK", 2**63)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="free space"):
        workflow_large_inputs.check_resources([tmp_path])


@pytest.mark.parametrize("delimiter,raw,steps", [
    (",", b"kind,value,unused\nkeep, one ,a\ndrop, two ,b\nkeep, three ,c\n", [
        {"action": "normalize", "column": "value", "params": {"case": "trim"}},
        {"action": "delete_rows_where", "column": "kind", "params": {"equals": "drop"}},
        {"action": "delete_row", "column": None, "params": {"row": 3}},
        {"action": "rename", "column": "value", "params": {"new_name": "result"}},
        {"action": "drop_column", "column": "unused", "params": {}},
    ]),
    ("\t", b'\xef\xbb\xbfkind\tvalue\nkeep\t"multi\nline"\ndrop\tvalue\n', [
        {"action": "delete_rows_where", "column": "kind", "params": {"equals": "drop"}},
    ]),
])
def test_large_csv_worker_matches_strict_engine(delimiter, raw, steps):
    from fbroom import strict_workflow, workflow_large_inputs

    original = strict_workflow.read_csv(raw, delimiter=delimiter)
    expected, expected_steps = strict_workflow.apply_steps(original, steps)
    result, peak = workflow_large_inputs.run_worker(raw, {
        "delimiter": delimiter, "expected_columns": original.columns,
        "mapping": {}, "steps": steps, "output": True,
    })
    assert base64.b64decode(result["content"]) == strict_workflow.write_csv(expected)
    assert result["steps"] == expected_steps
    assert result["input_rows"] == len(original.rows) and result["output_rows"] == len(expected.rows)
    assert 0 < peak <= workflow_large_inputs.WORKER_MEMORY_BYTES


def test_large_csv_worker_limits_and_size_aware_resources(tmp_path, monkeypatch):
    from fbroom import strict_workflow, workflow_large_inputs as large

    monkeypatch.setattr(large, "_available_memory", lambda: (900 * 1024**2, 900 * 1024**2))
    large.check_resources([tmp_path], 20 * 1024**2)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="current memory and storage budget"):
        large.check_resources([tmp_path], 100 * 1024**2)
    monkeypatch.setattr(large, "_available_memory", lambda: (700 * 1024**2, 2 * 1024**3))
    with pytest.raises(strict_workflow.WorkflowValidationError, match="current memory and storage budget"):
        large.check_resources([tmp_path], 100 * 1024**2)
    monkeypatch.setattr(
        large, "_available_memory",
        lambda: (large.RESERVE_BYTES + large.MIN_WORKER_MEMORY_BYTES,
                 large.RESERVE_BYTES + large.MIN_WORKER_MEMORY_BYTES),
    )
    with pytest.raises(strict_workflow.WorkflowValidationError, match="current memory and storage budget"):
        large.run_worker(b"a\n1\n", {"delimiter": ",", "output": True})


def test_desktop_large_csv_budgets_can_exceed_legacy_byte_ceilings(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from fbroom import workflow_large_inputs as large

    gib = 1024**3
    monkeypatch.setattr(large, "_available_memory", lambda: (4 * gib, 4 * gib))
    monkeypatch.setattr(large.shutil, "disk_usage", lambda path: SimpleNamespace(free=8 * gib))

    limits = large.check_resources([tmp_path], 150 * 1024**2)

    assert limits.max_input_bytes > 100 * 1024**2
    assert limits.max_output_bytes > 20 * 1024**2
    assert limits.worker_memory_bytes > 256 * 1024**2
    assert large.max_upload_size([tmp_path]) > 100 * 1024**2


def test_large_folder_scan_uses_current_resource_budget():
    from fbroom import strict_workflow, workflow_folder_inputs, workflow_schedule_files

    checked = []
    workflow_folder_inputs._check_scan_size(250 * 1024**2, True, checked.append)
    assert checked == [250 * 1024**2]

    def reject_size(_):
        raise strict_workflow.WorkflowValidationError("current device resource budget exceeded")

    with pytest.raises(workflow_schedule_files.ScheduleFileError, match="current device resource budget"):
        workflow_folder_inputs._check_scan_size(250 * 1024**2, True, reject_size)
    with pytest.raises(workflow_schedule_files.ScheduleFileError, match="200 MiB"):
        workflow_folder_inputs._check_scan_size(250 * 1024**2, False, None)


def test_cloud_large_csv_limits_follow_available_memory_and_storage():
    from fbroom import workflow_large_inputs as large

    gib = 1024**3
    limits = large._resource_limits_from(4 * gib, 4 * gib, 8 * gib, 200 * 1024**2)

    assert limits.max_input_bytes > 100 * 1024**2
    assert limits.max_output_bytes > 20 * 1024**2
    assert limits.worker_memory_bytes >= large.WORKER_MEMORY_BYTES

    with pytest.raises(large.strict_workflow.WorkflowValidationError, match="current memory and storage budget"):
        large._resource_limits_from(800 * 1024**2, 800 * 1024**2, 600 * 1024**2, 100 * 1024**2)


def test_linux_large_csv_worker_rechecks_and_tightens_resource_budgets(monkeypatch):
    from types import SimpleNamespace
    from fbroom import workflow_large_inputs as large

    current_limits = SimpleNamespace(max_output_bytes=32, worker_memory_bytes=64)
    calls = []
    monkeypatch.setattr(large.sys, "platform", "linux")
    monkeypatch.setattr(large, "check_resources", lambda paths, size: (
        calls.append((paths, size)) or current_limits
    ))
    monkeypatch.setattr(large, "_run_linux_worker", lambda data, options: (options, 1))
    options, _ = large.run_worker(b"a\n1\n", {
        "delimiter": ",", "output": True,
        "max_output_bytes": 48, "worker_memory_bytes": 96,
    }, resource_paths=["/app/data"])

    assert calls == [(["/app/data"], 4)]
    assert options["max_output_bytes"] == 32
    assert options["worker_memory_bytes"] == 64


def test_large_csv_worker_accepts_output_above_legacy_cap_when_budget_allows():
    from fbroom import workflow_csv_worker, workflow_large_inputs

    row = "x" * 110_000 + "\n"
    source = io.StringIO("value\n" + row * 200)
    result = workflow_csv_worker.process(source, {
        "delimiter": ",", "steps": [], "output": True,
        "max_output_bytes": 24 * 1024 * 1024,
    })

    assert len(base64.b64decode(result["content"])) > workflow_large_inputs.MAX_OUTPUT_BYTES


def test_large_csv_output_validation_uses_table_budget(monkeypatch):
    from types import SimpleNamespace
    from fbroom import strict_workflow, workflow_large_inputs as large

    monkeypatch.setattr(large, "MAX_OUTPUT_BYTES", 5)
    table = SimpleNamespace(columns=["a"], rows=[["x" * 10]], max_output_bytes=20)

    large.validate_output(table)

    limited_table = strict_workflow.WorkflowTable(columns=["a"], rows=[["x" * 10]])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="available output budget"):
        large.validate_output(limited_table)


def test_large_csv_worker_timeout_covers_blocked_input(monkeypatch):
    import sys
    import time
    from fbroom import strict_workflow, workflow_large_inputs as large

    original = large.subprocess.Popen
    script = "import json, os, time; print(json.dumps({'ready': os.getpid()}), flush=True); time.sleep(30)"
    monkeypatch.setattr(large, "WORKER_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(large.subprocess, "Popen", lambda command, **kwargs: original(
        [sys.executable, "-c", script], **kwargs
    ))
    started = time.monotonic()
    with pytest.raises(strict_workflow.WorkflowValidationError, match="timed out"):
        large.run_worker(b"x" * (1024 * 1024), {"delimiter": ",", "output": False})
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("raw,message", [
    (b"a,b\none\n", "has 1 fields"),
    (b"a\n\xff\n", "UTF-8"),
    (b"", "empty"),
])
def test_large_csv_worker_rejects_bad_inputs(raw, message):
    from fbroom import strict_workflow, workflow_large_inputs

    with pytest.raises(strict_workflow.WorkflowValidationError, match=message):
        workflow_large_inputs.run_worker(raw, {"delimiter": ",", "output": False})


def test_large_csv_worker_does_not_inherit_account_secrets(monkeypatch):
    from fbroom import workflow_large_inputs as large

    original = large.subprocess.Popen
    monkeypatch.setenv("FALCONBROOM_DESKTOP_SECRET", "synthetic-secret")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "synthetic-key")

    def checked(*args, **kwargs):
        assert "FALCONBROOM_DESKTOP_SECRET" not in kwargs["env"]
        assert "SUPABASE_SERVICE_ROLE_KEY" not in kwargs["env"]
        return original(*args, **kwargs)

    monkeypatch.setattr(large.subprocess, "Popen", checked)
    result, _ = large.run_worker(b"a\n1\n", {"delimiter": ",", "output": False})
    assert result["input_rows"] == 1


def test_automatic_large_csv_exceeds_legacy_byte_ceilings(desktop, tmp_path):
    from fbroom import strict_workflow, workflow_large_inputs

    client, headers, upload = desktop
    _, normalized = upload("a", "sample.csv", b"value\nx\n")
    saved = client.post("/desktop/reusable-workflows", headers=headers("a"), json={
        "name": "Resource-sized CSV", "source_path": normalized,
        "steps": [{"action": "normalize", "column": "value", "params": {"case": "trim"}}],
    })
    assert saved.status_code == 200, saved.text
    workflow_id = saved.json()["workflow"]["id"]
    assert client.post(f"/desktop/reusable-workflows/{workflow_id}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source = tmp_path / "full-size.csv"
    header = b"value\n"
    row = b" " + b"x" * 500 + b" " * 1700 + b"\n"
    with source.open("xb") as file:
        file.write(header)
        for _ in range(50_000):
            file.write(row)
    assert source.stat().st_size > workflow_large_inputs.MAX_INPUT_BYTES
    try:
        workflow_large_inputs.check_resources([tmp_path], source.stat().st_size)
    except strict_workflow.WorkflowValidationError as error:
        pytest.skip(str(error))
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow_id, "inputs": [{"kind": "local", "path": str(source)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "large_csv_inputs": True, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    tick = client.post(f"{endpoint}/tick", headers=headers("a"))
    assert tick.status_code == 200, tick.text
    assert tick.json()["schedule"]["last_result"]["status"] == "completed", tick.text
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    run = next(item for item in history if item.get("automatic_schedule_id") == schedule["id"])
    output = desktop_vault.read_bytes(Path(run["output_path"]))
    assert len(output) > workflow_large_inputs.MAX_OUTPUT_BYTES
    assert output.startswith(header + b"x" * 500 + b"\n")
    source.unlink()


def test_automatic_interruption_never_retries_without_user_action(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    schedule["state"] = "running"
    _make_automatic_schedule_due(schedule)
    recovered = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert recovered["state"] == "paused" and recovered["last_result"]["status"] == "interrupted"
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []
    skipped = client.post(f"{endpoint}/{schedule['id']}/skip", headers=headers("a")).json()["schedule"]
    assert skipped["state"] == "paused" and datetime.fromisoformat(skipped["next_due"]) > datetime.now(timezone.utc)
    assert client.post(f"{endpoint}/{schedule['id']}/skip", headers=headers("a")).status_code == 400
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None


def test_automatic_schedule_uses_explicit_mapping_and_saved_joins(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    joined = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json={
        "source_path": right, "left_key": "id", "right_key": "id", "join_type": "left",
    }).json()["workflow"]
    assert client.post(f"/desktop/reusable-workflows/{joined['id']}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    source = tmp_path / "new.csv"
    source.write_bytes(b"Customer,id,note\nAlice,001,hello\n")
    extra_right, _ = upload("a", "new_regions.csv", b"id,region,category\n001,West,retail\n")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": joined["id"], "inputs": [
        {"kind": "local", "path": str(source)}, {"kind": "vault", "path": extra_right}],
        "column_mapping": {"name": "Customer"}, "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True}
    rejected = client.post(endpoint, headers=headers("a"), json=body)
    assert rejected.status_code == 400 and "input 1: note" in rejected.text and "input 2: category" in rejected.text
    saved = client.post(endpoint, headers=headers("a"), json={**body, "allow_extra_columns": True})
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    assert schedule["extra_columns"] == [["note"], ["category"]]
    _make_automatic_schedule_due(schedule)
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["last_result"]["status"] == "completed", result
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert desktop_vault.read_bytes(Path(history[0]["output_path"])) == b"name,id,note,right.id,right.region,right.category\nalice,001,hello,001,West,retail\n"


def test_automatic_join_relationship_warning_is_opt_in(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\nBob,002\n")
    right, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    response = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json={
        "source_path": right, "left_key": "id", "right_key": "id", "join_type": "left",
    })
    assert response.status_code == 200, response.text
    joined = response.json()["workflow"]
    assert client.post(f"/desktop/reusable-workflows/{joined['id']}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": joined["id"], "inputs": [{"kind": "vault", "path": source},
            {"kind": "vault", "path": right}], "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "interval_days": 1, "confirm": True}
    for enabled in (False, True):
        response = client.post(endpoint, headers=headers("a"), json={**body, "warn_unmatched_joins": enabled})
        assert response.status_code == 200, response.text
        schedule = response.json()["schedule"]
        _make_automatic_schedule_due(schedule)
        result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
        assert result["state"] == "active"
        assert result["last_result"]["status"] == ("relationship_warning" if enabled else "completed")
        if enabled:
            assert "1 join-stage row" in result["last_result"]["message"]
            assert result["last_relationship_warning"]["unmatched_rows"] == 1
            with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
                desktop_vault.write_encrypted_bytes(Path(right), b"id,region\n001,West\n002,East\n")
            _make_automatic_schedule_due(result)
            resolved = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
            assert resolved["last_result"]["status"] == "completed"
            assert "last_relationship_warning" not in resolved
        assert client.post(f"{endpoint}/{schedule['id']}/remove", headers=headers("a")).status_code == 200
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    assert len(history) == 3 and all(run["status"] == "completed" for run in history)


def test_automatic_folder_inputs_match_and_detect_join_changes(desktop, tmp_path):
    client, headers, upload = desktop
    main_sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    right_sample, _ = upload("a", "regions.csv", b"id,region\n001,West\n")
    base = create_workflow(client, headers("a"), normalized).json()["workflow"]
    joined = client.post(f"/desktop/reusable-workflows/{base['id']}/save-join-version", headers=headers("a"), json={
        "source_path": right_sample, "left_key": "id", "right_key": "id", "join_type": "left",
    }).json()["workflow"]
    assert client.post(f"/desktop/reusable-workflows/{joined['id']}/approve", headers=headers("a"), json={"confirm": True}).status_code == 200
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {"workflow_id": joined["id"], "inputs": [
        {"kind": "folder", "path": str(left), "sample_path": main_sample,
         "folder_identity": main.workflow_schedule_files.folder_identity(str(left))},
        {"kind": "folder", "path": str(right), "sample_path": right_sample,
         "folder_identity": main.workflow_schedule_files.folder_identity(str(right))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "warn_unmatched_joins": True, "confirm": True}
    saved = client.post(endpoint, headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    left_file, right_file = left / "Sales.csv", right / "sales.csv"
    left_file.write_bytes(b"name,id\nAlice,001\nBob,002\n")
    old = (datetime.now().timestamp() - 120)
    os.utime(left_file, (old, old))
    _make_automatic_schedule_due(schedule)
    missing = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert missing["state"] == "paused" and "No matching input" in missing["last_result"]["message"]
    right_file.write_bytes(b"id,region\n001,West\n")
    os.utime(right_file, (old, old))
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    first = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert first["last_result"]["status"] == "relationship_warning", first
    drained = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert drained["last_result"]["status"] == "no_changes"
    assert drained["last_relationship_warning"]["run_id"] == first["last_result"]["run_id"]
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None
    right_file.write_bytes(b"id,region\n001,East\n002,North\n")
    os.utime(right_file, (old, old))
    _make_automatic_schedule_due(drained)
    second = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert second["last_result"]["status"] == "completed", second
    assert "last_relationship_warning" not in second
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    assert len(history) == 2
    assert history[0]["automatic_input_names"] == ["Sales.csv", "sales.csv"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert b"East" in desktop_vault.read_bytes(Path(history[0]["output_path"]))
    assert left_file.read_bytes() == b"name,id\nAlice,001\nBob,002\n"


def test_automatic_folder_waits_and_interruption_requires_reconciliation(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "input"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder),
        "sample_path": sample, "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    (folder / "new.csv").write_bytes(b"name,id\nAlice,001\n")
    _make_automatic_schedule_due(schedule)
    waiting = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert waiting["last_result"]["status"] == "waiting" and waiting["state"] == "active"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{schedule['id']}.json"
        record = main._read_record(path)
        record["state"] = "running"
        record["folder_inflight"] = {"key": "new", "name": "new.csv", "signature": "a" * 64}
        main._write_record(path, record)
    interrupted = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert interrupted["state"] == "paused" and interrupted["folder_pending"]["name"] == "new.csv"
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 409
    assert client.post(f"{endpoint}/{schedule['id']}/retry-input", headers=headers("a"), json={"confirm": False}).status_code == 400
    assert client.post(f"{endpoint}/{schedule['id']}/retry-input", headers=headers("a"), json={"confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200


def test_folder_recovery_only_when_completion_is_proven(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "input"
    folder.mkdir()
    file = folder / "test.csv"
    file.write_bytes(b"name,id\nAlice,001\n")
    old = datetime.now().timestamp() - 120
    os.utime(file, (old, old))
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    response = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder),
        "sample_path": sample, "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert response.status_code == 200, response.text
    schedule = response.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        path = main.RECIPES_DIR / f"{schedule['id']}.json"
        record = main._read_record(path)
        record.update(state="running", folder_inflight={"key": "test", "signature": "a" * 64,
                      "name": "test.csv", "recovery_protocol": 1})
        main._write_record(path, record)
    recovered = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert recovered["state"] == "active" and recovered["last_result"]["status"] == "recovered"
    completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert completed["last_result"]["status"] == "completed", completed
    run_id = completed["last_result"]["run_id"]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        record = main._read_record(path)
        signature = record["folder_ledger"].pop("test")
        record.update(state="running", folder_inflight={"key": "test", "signature": signature,
                      "name": "test.csv", "recovery_protocol": 1, "run_id": run_id})
        main._write_record(path, record)
    recovered = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert recovered["state"] == "active" and recovered["last_result"]["run_id"] == run_id
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]["last_result"]["status"] == "no_changes"
    assert len(client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]) == 1
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        record = main._read_record(path)
        record.update(state="running", folder_inflight={"key": "test", "signature": signature,
                      "name": "test.csv", "recovery_protocol": 1, "run_id": run_id})
        record["output_folder"] = str(folder)
        main._write_record(path, record)
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["state"] == "paused" and paused["folder_pending"]["run_id"] == run_id
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        record = main._read_record(path)
        record["state"] = "running"
        record["output_folder"] = None
        main._write_record(path, record)
        run_path = main.HISTORY_DIR / f"{run_id}.json"
        run = main._read_record(run_path)
        desktop_vault.write_encrypted_bytes(Path(run["output_path"]), b"different output")
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["state"] == "paused" and paused["folder_pending"]["run_id"] == run_id
    assert "does not match" in paused["last_result"]["message"]


def test_automatic_folder_ambiguity_and_schema_drift_pause(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "input"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder),
        "sample_path": sample, "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    first, duplicate = folder / "sales.csv", folder / "sales.tsv"
    first.write_bytes(b"unexpected,id\nAlice,001\n")
    duplicate.write_bytes(b"name\tid\nAlice\t001\n")
    old = datetime.now().timestamp() - 120
    os.utime(first, (old, old))
    os.utime(duplicate, (old, old))
    _make_automatic_schedule_due(schedule)
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["state"] == "paused" and "ambiguous" in paused["last_result"]["message"]
    duplicate.unlink()
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    drift = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert drift["state"] == "paused" and "columns changed" in drift["last_result"]["message"]
    schema_review = client.post(f"{endpoint}/{schedule['id']}/schema-review", headers=headers("a"))
    assert schema_review.status_code == 200 and schema_review.json()["folder_input"] == "sales.csv"
    schema_approved = client.post(f"{endpoint}/{schedule['id']}/schema-approve", headers=headers("a"), json={
        "review_token": schema_review.json()["review_token"],
        "column_mapping": {"name": "unexpected", "id": "id"}, "confirm": True,
    })
    assert schema_approved.status_code == 200, schema_approved.text
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["last_result"]["status"] == "completed", result


def test_automatic_folder_drains_each_input_and_rejects_replaced_folder(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "input"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "folder", "path": str(folder),
        "sample_path": sample, "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    old = datetime.now().timestamp() - 120
    for name in ("one.csv", "two.csv"):
        path = folder / name
        path.write_bytes(b"name,id\nAlice,001\n")
        os.utime(path, (old, old))
    _make_automatic_schedule_due(schedule)
    for _ in range(2):
        result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
        assert result["last_result"]["status"] == "completed", result
    assert len(client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]) == 2
    drained = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert drained["last_result"]["status"] == "no_changes"
    folder.rename(tmp_path / "old-input")
    folder.mkdir()
    _make_automatic_schedule_due(drained)
    replaced = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert replaced["state"] == "paused" and "folder has changed" in replaced["last_result"]["message"]
    assert len(client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]) == 2


def test_automatic_retention_rechecks_references_and_review_leases(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    original = tmp_path / "business.csv"
    original.write_bytes(b"name,id\nAlice,001\n")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "local", "path": str(original)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert completed["last_result"]["status"] == "completed", completed
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    run = history[0]
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        run_path = main.HISTORY_DIR / f"{run['id']}.json"
        schedule_path = main.RECIPES_DIR / f"{schedule['id']}.json"
        record = main._read_record(run_path)
        record["started_at"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        main._write_record(run_path, record)
        source = main.UPLOAD_DIR / run["input_name"]
        meta = source.with_name(source.name + ".meta.json")
        old = (datetime.now(timezone.utc) - timedelta(days=90)).timestamp()
        os.utime(desktop_vault.encrypted_path(source), (old, old))
        assert main._read_record(meta)["automatic_schedule_id"] == schedule["id"]
    retention = "/desktop/reusable-workflows/retention"
    settings = {"schedule_id": schedule["id"], "mode": "age", "value": 30}
    assert client.post(f"{retention}/preview", headers=headers("b"), json=settings).status_code == 404
    assert client.post(f"{retention}/preview", headers=headers("a"), json={
        **settings, "mode": "count", "value": 1,
    }).json()["candidates"] == []
    candidates = client.post(f"{retention}/preview", headers=headers("a"), json=settings).json()["candidates"]
    run_candidate = next(item for item in candidates if item["kind"] == "run")
    snapshot = next(item for item in candidates if item["kind"] == "snapshot")
    assert run_candidate["blocked"] and snapshot["blocked"]
    assert client.post(f"{retention}/remove", headers=headers("a"), json={
        **settings, "kind": "run", "identifier": run["id"], "confirm": True,
    }).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        schedule_record = main._read_record(schedule_path)
        schedule_record["last_result"] = None
        main._write_record(schedule_path, schedule_record)
    delete_run = {**settings, "kind": "run", "identifier": run["id"], "confirm": True}
    assert client.post(f"{retention}/remove", headers=headers("a"), json={**delete_run, "confirm": False}).status_code == 400
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        reference = main.HISTORY_DIR / "workflowreference_test.json"
        main._write_record(reference, {"run_id": run["id"]})
    assert client.post(f"{retention}/remove", headers=headers("a"), json=delete_run).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        main._delete_record(reference)
    removed = client.post(f"{retention}/remove", headers=headers("a"), json=delete_run)
    assert removed.status_code == 200, removed.text
    candidates = client.post(f"{retention}/preview", headers=headers("a"), json=settings).json()["candidates"]
    snapshot = next(item for item in candidates if item["kind"] == "snapshot")
    assert "review" in snapshot["blocked"].lower()
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        metadata = main._read_record(meta)
        metadata["review_protected_until"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        main._write_record(meta, metadata)
    candidates = client.post(f"{retention}/preview", headers=headers("a"), json=settings).json()["candidates"]
    assert next(item for item in candidates if item["kind"] == "snapshot")["blocked"] is None
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        conversion = main.UPLOAD_DIR / "converted.json"
        converted_csv = main.UPLOAD_DIR / "converted.csv"
        desktop_vault.write_encrypted_bytes(converted_csv, b"example\n")
        main._write_record(conversion, {"source_path": str(source)})
    snapshot_removal = {**settings, "kind": "snapshot", "identifier": source.name, "confirm": True}
    assert client.post(f"{retention}/remove", headers=headers("a"), json=snapshot_removal).status_code == 409
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        desktop_vault.delete(conversion)
        desktop_vault.delete(converted_csv)
    removed = client.post(f"{retention}/remove", headers=headers("a"), json={
        **snapshot_removal,
    })
    assert removed.status_code == 200, removed.text
    assert original.read_bytes() == b"name,id\nAlice,001\n"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert not desktop_vault.exists(source) and not desktop_vault.exists(meta)


@pytest.mark.parametrize("delivery_format", ["plaintext", "encrypted_zip"])
def test_automatic_delivery_failure_keeps_vault_output_without_retry(desktop, tmp_path, monkeypatch, delivery_format):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "output_folder": str(tmp_path), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(tmp_path)), "delivery_format": delivery_format, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)

    def fail_delivery(*args):
        raise main.workflow_schedule_files.ScheduleFileError("Delivery unavailable.")

    monkeypatch.setattr(main.workflow_schedule_files, "deliver", fail_delivery)
    result = client.post(f"{endpoint}/tick", headers=headers("a"), json={
        "passphrases": {schedule["id"]: "synthetic passphrase 12345"},
    }).json()["schedule"]
    assert result["state"] == "paused" and result["last_result"]["status"] == "delivery_failed"
    assert result["last_result"]["run_id"]
    history = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    assert len(history) == 1 and history[0]["status"] == "completed"
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    assert client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"] is None


def test_scheduled_delivery_does_not_overwrite_existing_file(tmp_path):
    file = tmp_path / "workflowrun_example.csv"
    file.write_bytes(b"existing")
    identity = main.workflow_schedule_files.folder_identity(str(tmp_path))
    with pytest.raises(main.workflow_schedule_files.ScheduleFileError, match="never overwritten"):
        main.workflow_schedule_files.deliver(str(tmp_path), file.name, b"new", identity)
    assert file.read_bytes() == b"existing"


def test_scheduled_bundle_publication_is_all_or_nothing_on_failure(tmp_path, monkeypatch):
    files = main.workflow_schedule_files
    identity = files.folder_identity(str(tmp_path))
    target = tmp_path / "workflowrun_example.zip"
    target.write_bytes(b"existing")
    with pytest.raises(files.ScheduleFileError):
        files.deliver_atomic(str(tmp_path), target.name, b"new", identity)
    assert target.read_bytes() == b"existing"
    assert not list(tmp_path.glob(".falconbroom-*.tmp"))
    target.unlink()

    def fail_rename(*args):
        raise OSError("rename unavailable")

    monkeypatch.setattr(files.workflow_delivery_windows, "_rename", fail_rename)
    with pytest.raises(files.ScheduleFileError):
        files.deliver_atomic(str(tmp_path), target.name, b"new", identity)
    assert not target.exists()
    assert not list(tmp_path.glob(".falconbroom-*.tmp"))


def test_scheduled_bundle_reports_incomplete_temporary_cleanup_failure(tmp_path, monkeypatch):
    files = main.workflow_schedule_files
    target = tmp_path / "workflowrun_example.zip"
    identity = files.folder_identity(str(tmp_path))
    def fail_rename(*args):
        raise OSError("rename unavailable")
    def fail_cleanup(*args):
        raise files.workflow_delivery_windows.DeliveryError("Could not remove an incomplete temporary output")
    monkeypatch.setattr(files.workflow_delivery_windows, "_rename", fail_rename)
    monkeypatch.setattr(files.workflow_delivery_windows, "_delete_on_close", fail_cleanup)
    with pytest.raises(files.ScheduleFileError, match="incomplete temporary output"):
        files.deliver_atomic(str(tmp_path), target.name, b"complete", identity)
    assert not target.exists()
    for path in tmp_path.glob(".falconbroom-*.tmp"):
        path.unlink()


def test_large_scheduled_output_delivery_has_no_fixed_20_mib_ceiling(monkeypatch):
    files = main.workflow_schedule_files
    delivered = []

    def publish(folder, filename, data, identity, temporary_name):
        delivered.append((filename, len(data)))
        return "saved"

    monkeypatch.setattr(files.workflow_delivery_windows, "publish", publish)
    data = b"x" * (files.MAX_BYTES + 1)

    assert files.deliver("folder", "large.csv", data, {}) == "saved"
    assert delivered == [("large.csv", files.MAX_BYTES + 1)]


def test_delivery_locks_folder_and_ancestors_against_rename(tmp_path, monkeypatch):
    files = main.workflow_schedule_files
    folder = tmp_path / "destination"
    folder.mkdir()
    identity = files.folder_identity(str(folder))
    original = files.workflow_delivery_windows._rename
    def check_locks(*args):
        with pytest.raises(OSError):
            folder.rename(tmp_path / "moved")
        with pytest.raises(OSError):
            tmp_path.rename(tmp_path.with_name(tmp_path.name + "-moved"))
        return original(*args)
    monkeypatch.setattr(files.workflow_delivery_windows, "_rename", check_locks)
    delivered = files.deliver(str(folder), "report.csv", b"result", identity)
    assert Path(delivered).read_bytes() == b"result"


def test_delivery_supports_unicode_folder_names(tmp_path):
    files = main.workflow_schedule_files
    folder = tmp_path / "report-\U0001f4ca"
    folder.mkdir()
    identity = files.folder_identity(str(folder))
    result = files.deliver(str(folder), "report.csv", b"result", identity)
    assert Path(result).read_bytes() == b"result"


def test_delivery_rejects_directory_symlinks(tmp_path):
    files = main.workflow_schedule_files
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "redirect"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Windows does not permit creating a directory symlink for this user")
    with pytest.raises(files.ScheduleFileError):
        files.folder_identity(str(link))
    with pytest.raises(files.ScheduleFileError):
        files.folder_identity(str(link / "child"))


def test_delivery_resists_reparse_added_after_folder_open(tmp_path, monkeypatch):
    import ctypes
    import struct
    from ctypes import wintypes

    files = main.workflow_schedule_files
    windows = files.workflow_delivery_windows
    folder, target = tmp_path / "destination", tmp_path / "redirected"
    folder.mkdir()
    target.mkdir()
    identity = files.folder_identity(str(folder))
    original = windows._open_relative

    def redirect_before_create(nt, parent, name, *, create=False):
        if create:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            kernel.CreateFileW.restype = wintypes.HANDLE
            kernel.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
            kernel.DeviceIoControl.restype = wintypes.BOOL
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.CreateFileW(str(folder), 0x40000000, 3, None, 3, 0x02200000, None)
            if handle == ctypes.c_void_p(-1).value:
                pytest.skip("Cannot open a test directory to add a junction")
            substitute = ("\\??\\" + str(target)).encode("utf-16-le")
            print_name = str(target).encode("utf-16-le")
            names = substitute + b"\0\0" + print_name + b"\0\0"
            payload = struct.pack("<IHHHHHH", 0xA0000003, 8 + len(names), 0, 0, len(substitute),
                                  len(substitute) + 2, len(print_name)) + names
            buffer = ctypes.create_string_buffer(payload)
            returned = wintypes.DWORD()
            try:
                if not kernel.DeviceIoControl(handle, 0x900A4, buffer, len(payload), None, 0, ctypes.byref(returned), None):
                    pytest.skip("Cannot add a test junction to an open directory")
            finally:
                kernel.CloseHandle(handle)
        return original(nt, parent, name, create=create)

    monkeypatch.setattr(windows, "_open_relative", redirect_before_create)
    with pytest.raises(files.ScheduleFileError):
        files.deliver(str(folder), "report.csv", b"private", identity)
    assert not (target / "report.csv").exists()
    assert not list(target.glob(".falconbroom-*.tmp"))


def test_automatic_schedule_requires_folder_reauthorization_on_replacement_or_legacy_record(desktop, tmp_path):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    folder = tmp_path / "delivery"
    folder.mkdir()
    body = {
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "output_folder": str(folder), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(folder)), "confirm": True,
    }
    assert client.post(endpoint, headers=headers("a"), json={**body, "output_folder_identity": None}).status_code == 400
    saved = client.post(endpoint, headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    original = tmp_path / "original"
    folder.rename(original)
    folder.mkdir()
    assert client.post(endpoint, headers=headers("a"), json=body).status_code == 400
    _make_automatic_schedule_due(schedule)
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["state"] == "paused" and paused["last_result"]["status"] == "folder_reauthorization_required"
    assert not list(folder.iterdir()) and not list(original.iterdir())
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []
    reauthorize = f"{endpoint}/{schedule['id']}/reauthorize-folder"
    assert client.post(reauthorize, headers=headers("b"), json={"output_folder": str(folder), "confirm": True}).status_code == 404
    assert client.post(reauthorize, headers=headers("a"), json={"output_folder": str(folder), "confirm": False}).status_code == 400
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 409
    inspected = client.post(f"{endpoint}/inspect-folder", headers=headers("a"), json={"output_folder": str(folder)})
    assert inspected.status_code == 200, inspected.text
    folder.rename(tmp_path / "replaced-after-inspection")
    folder.mkdir()
    assert client.post(reauthorize, headers=headers("a"), json={"output_folder": str(folder), "output_folder_identity": inspected.json()["identity"], "confirm": True}).status_code == 400
    inspected = client.post(f"{endpoint}/inspect-folder", headers=headers("a"), json={"output_folder": str(folder)})
    assert client.post(reauthorize, headers=headers("a"), json={"output_folder": str(folder), "output_folder_identity": inspected.json()["identity"], "confirm": True}).status_code == 200
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["last_result"]["status"] == "completed", result
    assert Path(result["last_result"]["delivery_path"]).parent == folder
    _make_automatic_schedule_due(result)
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        schedule_path = main.RECIPES_DIR / f"{schedule['id']}.json"
        legacy_record = main._read_record(schedule_path)
        legacy_record.pop("output_folder_identity")
        main._write_record(schedule_path, legacy_record)
    legacy = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert legacy["state"] == "paused" and legacy["last_result"]["status"] == "folder_reauthorization_required"


def test_schedule_rechecks_folder_at_publication(desktop, tmp_path, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    folder = tmp_path / "delivery"
    folder.mkdir()
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "output_folder": str(folder),
        "output_folder_identity": main.workflow_schedule_files.folder_identity(str(folder)), "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    _make_automatic_schedule_due(saved.json()["schedule"])
    deliver = main.workflow_schedule_files.deliver
    moved = tmp_path / "moved"
    def replace_before_publication(*args):
        folder.rename(moved)
        folder.mkdir()
        return deliver(*args)
    monkeypatch.setattr(main.workflow_schedule_files, "deliver", replace_before_publication)
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["state"] == "paused" and result["last_result"]["status"] == "delivery_failed"
    assert "changed" in result["last_result"]["message"]
    assert not list(folder.iterdir()) and not list(moved.iterdir())
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"][0]["status"] == "completed"


def test_scheduled_encrypted_zip_uses_session_passphrase_and_pauses_when_missing(desktop, tmp_path):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    body = {
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "output_folder": str(tmp_path), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(tmp_path)), "delivery_format": "encrypted_zip", "confirm": True,
    }
    assert client.post(endpoint, headers=headers("a"), json={**body, "output_folder": None}).status_code == 400
    saved = client.post(endpoint, headers=headers("a"), json=body)
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    _make_automatic_schedule_due(schedule)
    result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert result["state"] == "paused" and result["last_result"]["status"] == "passphrase_required"
    assert client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"] == []
    assert not list(tmp_path.glob("*.zip"))
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    result = client.post(f"{endpoint}/tick", headers=headers("a"), json={"passphrases": {schedule["id"]: "short"}}).json()["schedule"]
    assert result["state"] == "paused" and result["last_result"]["status"] == "passphrase_required"
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    password = "synthetic passphrase 12345"
    assert client.post(f"{endpoint}/tick", headers=headers("b"), json={"passphrases": {schedule["id"]: password}}).json()["schedule"] is None
    result = client.post(f"{endpoint}/tick", headers=headers("a"), json={"passphrases": {schedule["id"]: password}})
    assert result.status_code == 200, result.text
    completed = result.json()["schedule"]
    assert completed["state"] == "active" and completed["last_result"]["status"] == "completed"
    path = Path(completed["last_result"]["delivery_path"])
    assert path.suffix == ".zip" and b"alice" not in path.read_bytes()
    with pyzipper.AESZipFile(path) as archive:
        assert archive.namelist() == ["export.csv"]
        with pytest.raises(RuntimeError):
            archive.read("export.csv", pwd=b"wrong password")
        assert archive.read("export.csv", pwd=password.encode()) == b"name,id\nalice,001\n"
    assert password not in json.dumps(completed)
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        record = desktop_vault.read_bytes(main.RECIPES_DIR / f"{schedule['id']}.json")
        assert password.encode() not in record
    assert client.post(f"{endpoint}/tick", headers=headers("a"), json={"passphrases": {schedule["id"]: password}}).json()["schedule"] is None


def test_remembered_zip_passphrase_is_opt_in_private_and_removable(desktop, tmp_path, caplog):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    password = "synthetic remembered passphrase 12345"
    session_password = "synthetic session passphrase 12345"
    body = {
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "output_folder": str(tmp_path), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(tmp_path)), "delivery_format": "encrypted_zip", "confirm": True,
    }
    assert client.post(endpoint, headers=headers("a"), json={**body, "passphrase": password}).status_code == 400
    assert client.post(endpoint, headers=headers("a"), json={**body, "remember_passphrase": True, "passphrase": "short"}).status_code == 400
    assert client.post(endpoint, headers=headers("a"), json={
        **body, "delivery_format": "plaintext", "remember_passphrase": True, "passphrase": password,
    }).status_code == 400
    response = client.post(endpoint, headers=headers("a"), json={
        **body, "remember_passphrase": True, "passphrase": password,
    })
    assert response.status_code == 200, response.text
    schedule = response.json()["schedule"]
    schedule_id = schedule["id"]
    assert schedule["passphrase_remembered"] is True
    assert password not in response.text and "zip_passphrase" not in schedule
    assert password not in client.get(endpoint, headers=headers("a")).text
    assert client.get(endpoint, headers=headers("b")).json()["schedules"] == []
    assert client.get(f"/recipes/{schedule_id}", headers=headers("a")).status_code == 404
    assert client.post(f"{endpoint}/{schedule_id}/forget-passphrase", headers=headers("b")).status_code == 404
    assert client.post(f"{endpoint}/{schedule_id}/remember-passphrase", headers=headers("b"), json={
        "passphrase": password, "confirm": True,
    }).status_code == 404
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        record_path = main.RECIPES_DIR / f"{schedule_id}.json"
        encrypted = desktop_vault.encrypted_path(record_path)
        assert not record_path.exists() and password.encode() not in encrypted.read_bytes()
        stored = main._read_record(record_path)
        assert stored["zip_passphrase"] == password
        stored["next_due"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        main._write_record(record_path, stored)
    delivered = client.post(f"{endpoint}/tick", headers=headers("a"))
    assert delivered.status_code == 200 and password not in delivered.text
    completed = delivered.json()["schedule"]
    assert completed["state"] == "active" and completed["last_result"]["status"] == "completed"
    with pyzipper.AESZipFile(Path(completed["last_result"]["delivery_path"])) as archive:
        assert archive.read("export.csv", pwd=password.encode()) == b"name,id\nalice,001\n"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        stored = main._read_record(record_path)
        stored["next_due"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        main._write_record(record_path, stored)
    overridden = client.post(f"{endpoint}/tick", headers=headers("a"), json={
        "passphrases": {schedule_id: session_password},
    })
    assert overridden.status_code == 200 and session_password not in overridden.text
    with pyzipper.AESZipFile(Path(overridden.json()["schedule"]["last_result"]["delivery_path"])) as archive:
        assert archive.read("export.csv", pwd=session_password.encode()) == b"name,id\nalice,001\n"
    forgotten = client.post(f"{endpoint}/{schedule_id}/forget-passphrase", headers=headers("a"))
    assert forgotten.status_code == 200 and forgotten.json()["schedule"]["passphrase_remembered"] is False
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        stored = main._read_record(record_path)
        assert "zip_passphrase" not in stored
        stored["next_due"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        main._write_record(record_path, stored)
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["state"] == "paused" and paused["last_result"]["status"] == "passphrase_required"
    replacement = "synthetic replacement passphrase 12345"
    saved = client.post(f"{endpoint}/{schedule_id}/remember-passphrase", headers=headers("a"), json={
        "passphrase": replacement, "confirm": True,
    })
    assert saved.status_code == 200 and saved.json()["schedule"]["passphrase_remembered"] is True
    assert replacement not in saved.text
    assert client.post(f"{endpoint}/{schedule_id}/resume", headers=headers("a")).status_code == 200
    rerun = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    with pyzipper.AESZipFile(Path(rerun["last_result"]["delivery_path"])) as archive:
        assert archive.read("export.csv", pwd=replacement.encode()) == b"name,id\nalice,001\n"
    with pyzipper.AESZipFile(Path(completed["last_result"]["delivery_path"])) as archive:
        assert archive.read("export.csv", pwd=password.encode()) == b"name,id\nalice,001\n"
    assert password not in caplog.text and replacement not in caplog.text
    assert client.post(f"{endpoint}/{schedule_id}/remove", headers=headers("a")).status_code == 200
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        assert not desktop_vault.exists(record_path)


def test_remember_passphrase_rejects_unconfirmed_or_failed_storage(desktop, tmp_path, monkeypatch):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "interval_days": 1,
        "output_folder": str(tmp_path), "output_folder_identity": main.workflow_schedule_files.folder_identity(str(tmp_path)), "delivery_format": "encrypted_zip", "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule_id = saved.json()["schedule"]["id"]
    password = "synthetic remembered passphrase 12345"
    assert client.post(f"{endpoint}/{schedule_id}/remember-passphrase", headers=headers("a"), json={
        "passphrase": password, "confirm": False,
    }).status_code == 400
    original = main._write_record
    def fail_secret_write(path, record):
        if record.get("zip_passphrase"):
            raise desktop_vault.DesktopVaultError("Synthetic storage failure")
        return original(path, record)
    monkeypatch.setattr(main, "_write_record", fail_secret_write)
    failed = client.post(f"{endpoint}/{schedule_id}/remember-passphrase", headers=headers("a"), json={
        "passphrase": password, "confirm": True,
    })
    assert failed.status_code == 500 and password not in failed.text
    listed = client.get(endpoint, headers=headers("a")).json()["schedules"]
    assert listed[0]["passphrase_remembered"] is False


def test_automatic_schema_change_requires_fresh_explicit_approval(desktop, tmp_path):
    client, headers, upload = desktop
    _, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    source = tmp_path / "scheduled.csv"
    source.write_bytes(b"name,id\nAlice,001\n")
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "local", "path": str(source)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    source.write_bytes(b"name,customer_id\nAlice,001\n")
    _make_automatic_schedule_due(schedule)
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["state"] == "paused"
    assert paused["last_result"]["status"] == "schema_review_required"
    review_endpoint = f"{endpoint}/{schedule['id']}/schema-review"
    review = client.post(review_endpoint, headers=headers("a"))
    assert review.status_code == 200, review.text
    data = review.json()
    assert data["inputs"][0]["format"] == "csv"
    assert data["inputs"][0]["columns"] == ["name", "customer_id"]
    source.write_bytes(b"name,customer_id\nBob,002\n")
    approve_endpoint = f"{endpoint}/{schedule['id']}/schema-approve"
    stale = client.post(approve_endpoint, headers=headers("a"), json={
        "review_token": data["review_token"],
        "column_mapping": {"name": "name", "id": "customer_id"},
        "confirm": True,
    })
    assert stale.status_code == 409
    refreshed = client.post(review_endpoint, headers=headers("a")).json()
    approved = client.post(approve_endpoint, headers=headers("a"), json={
        "review_token": refreshed["review_token"],
        "column_mapping": {"name": "name", "id": "customer_id"},
        "confirm": True,
    })
    assert approved.status_code == 200, approved.text
    assert approved.json()["schedule"]["state"] == "paused"
    assert approved.json()["schedule"]["input_columns"] == [["name", "customer_id"]]
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert completed["last_result"]["status"] == "completed", completed


def test_automatic_folder_schema_review_retries_the_same_candidate(desktop, tmp_path):
    client, headers, upload = desktop
    sample, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    folder = tmp_path / "folder-input"
    folder.mkdir()
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    saved = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"],
        "inputs": [{"kind": "folder", "path": str(folder), "sample_path": sample,
                    "folder_identity": main.workflow_schedule_files.folder_identity(str(folder))}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    schedule = saved.json()["schedule"]
    candidate = folder / "sales.csv"
    candidate.write_bytes(b"name,customer_id\nAlice,001\n")
    old = datetime.now().timestamp() - 120
    os.utime(candidate, (old, old))
    _make_automatic_schedule_due(schedule)
    paused = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert paused["last_result"]["status"] == "schema_review_required"
    review = client.post(f"{endpoint}/{schedule['id']}/schema-review", headers=headers("a"))
    assert review.status_code == 200, review.text
    assert review.json()["folder_input"] == "sales.csv"
    approved = client.post(f"{endpoint}/{schedule['id']}/schema-approve", headers=headers("a"), json={
        "review_token": review.json()["review_token"],
        "column_mapping": {"name": "name", "id": "customer_id"},
        "confirm": True,
    })
    assert approved.status_code == 200, approved.text
    assert client.post(f"{endpoint}/{schedule['id']}/resume", headers=headers("a")).status_code == 200
    completed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert completed["last_result"]["status"] == "completed", completed
    assert completed["last_result"]["input_name"] == "sales.csv"


def test_automatic_workflow_connection_queues_verified_output_and_runs_downstream(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    base = {
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "interval_days": 1, "confirm": True,
    }
    upstream_response = client.post(endpoint, headers=headers("a"), json={
        **base, "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    })
    downstream_response = client.post(endpoint, headers=headers("a"), json={
        **base, "first_due": (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(),
    })
    assert upstream_response.status_code == downstream_response.status_code == 200
    upstream = upstream_response.json()["schedule"]
    downstream = downstream_response.json()["schedule"]
    _make_automatic_schedule_due(upstream)
    upstream_result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert upstream_result["last_result"]["status"] == "completed", upstream_result
    assert client.post(f"{endpoint}/connections", headers=headers("b"), json={
        "upstream_schedule_id": upstream["id"], "downstream_schedule_id": downstream["id"],
        "confirm": True,
    }).status_code == 404
    connected = client.post(f"{endpoint}/connections", headers=headers("a"), json={
        "upstream_schedule_id": upstream["id"], "downstream_schedule_id": downstream["id"],
        "confirm": True,
    })
    assert connected.status_code == 200, connected.text
    _make_automatic_schedule_due(connected.json()["upstream"])
    upstream_result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert upstream_result["last_result"]["status"] == "completed", upstream_result
    queued = client.get(endpoint, headers=headers("a")).json()["schedules"]
    target = next(item for item in queued if item["id"] == downstream["id"])
    assert len(target["connection_pending"]) == 1
    assert upstream_result["connection_backlog"]["outbox_pending"] == 0
    upstream_run_id = upstream_result["last_result"]["run_id"]
    protected_delete = client.post(
        f"/desktop/reusable-workflows/history/{upstream_run_id}/delete",
        headers=headers("a"), json={"confirm": True},
    )
    assert protected_delete.status_code == 409
    assert client.post(f"{endpoint}/{downstream['id']}/pause", headers=headers("a")).status_code == 200
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        upstream_path = main.HISTORY_DIR / f"{upstream_result['last_result']['run_id']}.json"
        upstream_run = main._read_record(upstream_path)
        upstream_run["connection_outbox"][0]["status"] = "pending"
        main._write_record(upstream_path, upstream_run)
        upstream_record = main._read_record(main.RECIPES_DIR / f"{upstream['id']}.json")
        upstream_record["connection_outbox_runs"] = {
            upstream_run["id"]: [dict(upstream_run["connection_outbox"][0])],
        }
        upstream_record["connection_outbox_pending"] = 1
        main._write_record(main.RECIPES_DIR / f"{upstream['id']}.json", upstream_record)
    assert client.post(f"{endpoint}/tick", headers=headers("a")).status_code == 200
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        stored = main._read_record(main.RECIPES_DIR / f"{downstream['id']}.json")
        upstream_run = main._read_record(upstream_path)
        assert len(stored["connection_queue"]) == 1
        assert upstream_run["connection_outbox"][0]["status"] == "queued"
    queue_id = target["connection_pending"][0]["id"]
    skipped = client.post(
        f"{endpoint}/{downstream['id']}/connections/queue/{queue_id}/skip",
        headers=headers("a"), json={"confirm": True},
    )
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["schedule"]["connection_pending"] == []
    assert len(skipped.json()["schedule"]["connection_dead_letters"]) == 1
    dead_id = skipped.json()["schedule"]["connection_dead_letters"][0]["id"]
    replayed = client.post(
        f"{endpoint}/{downstream['id']}/connections/dead-letters/{dead_id}/retry",
        headers=headers("a"), json={"confirm": True},
    )
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["schedule"]["connection_pending"][0]["id"] == queue_id
    assert replayed.json()["schedule"]["state"] == "active"
    downstream_result = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert downstream_result["last_result"]["status"] == "completed", downstream_result
    assert downstream_result["connection_pending"] == []
    downstream_run_id = downstream_result["last_result"]["run_id"]
    downstream_history = next(run for run in client.get(
        "/desktop/reusable-workflows/history", headers=headers("a"),
    ).json()["history"] if run["id"] == downstream_run_id)
    assert downstream_history["connection"]["upstream_schedule_id"] == upstream["id"]
    assert downstream_history["connection"]["upstream_run_id"] == upstream_run_id
    assert downstream_history["connection_gate"]["status"] == "passed"
    with account_workspace("https://project.supabase.co", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"):
        upstream_record = main._read_record(main.RECIPES_DIR / f"{upstream['id']}.json")
        stored = main._read_record(main.RECIPES_DIR / f"{downstream['id']}.json")
        upstream_run = main._read_record(main.HISTORY_DIR / f"{upstream_run_id}.json")
        connection = upstream_record["connections"][0]
        stored["connection_receipts"].pop(f"{connection['id']}:{upstream_run_id}")
        queue_item = {
            "id": uuid4().hex, "connection_id": connection["id"],
            "upstream_schedule_id": upstream["id"], "upstream_run_id": upstream_run_id,
            "output_name": None, "sha256": upstream_run["output_sha256"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        stored["connection_queue"].append(queue_item)
        stored["connection_inflight"] = {
            "queue_id": queue_item["id"], "upstream_run_id": upstream_run_id,
            "downstream_run_id": downstream_run_id,
        }
        stored["state"] = "running"
        main._write_record(main.RECIPES_DIR / f"{downstream['id']}.json", stored)
    recovered = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert recovered["last_result"]["status"] == "connection_recovered"
    assert recovered["connection_pending"] == []
    assert recovered["last_result"]["run_id"] == downstream_run_id
    assert len(client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]) == 3


def test_automatic_connection_waits_for_change_report_success(desktop, tmp_path):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\nBob,002\n")
    workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    local = tmp_path / "upstream.csv"
    local.write_bytes(b"name,id\nAlice,001\nBob,002\n")
    upstream_response = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "local", "path": str(local)}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "interval_days": 1, "incremental_key": "id", "confirm": True,
    })
    downstream_response = client.post(endpoint, headers=headers("a"), json={
        "workflow_id": workflow["id"], "inputs": [{"kind": "vault", "path": source}],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(),
        "interval_days": 1, "confirm": True,
    })
    assert upstream_response.status_code == downstream_response.status_code == 200
    upstream = upstream_response.json()["schedule"]
    downstream = downstream_response.json()["schedule"]
    _make_automatic_schedule_due(upstream)
    baseline = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert baseline["last_result"]["status"] == "completed", baseline
    connected = client.post(f"{endpoint}/connections", headers=headers("a"), json={
        "upstream_schedule_id": upstream["id"], "downstream_schedule_id": downstream["id"],
        "confirm": True,
    })
    assert connected.status_code == 200, connected.text
    local.write_bytes(b"name,id\nAlice,001\nBob,001\n")
    _make_automatic_schedule_due(connected.json()["upstream"])
    failed = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert failed["last_result"]["status"] == "change_report_failed"
    schedules = client.get(endpoint, headers=headers("a")).json()["schedules"]
    target = next(item for item in schedules if item["id"] == downstream["id"])
    assert target["connection_pending"] == []
    runs = client.get("/desktop/reusable-workflows/history", headers=headers("a")).json()["history"]
    failed_run = next(run for run in runs if run["id"] == failed["last_result"]["run_id"])
    assert failed_run["connection_gate"]["status"] == "failed"
    assert failed_run["connection_gate"]["failed_check"] == "configured_change_report"


def test_automatic_workflow_connection_selects_branch_and_rejects_cycles(desktop):
    client, headers, upload = desktop
    source, normalized = upload("a", "initial.csv", b"name,id\nAlice,001\n")
    base_workflow = create_workflow(client, headers("a"), normalized).json()["workflow"]
    branch_response = client.post(
        f"/desktop/reusable-workflows/{base_workflow['id']}/save-branch-version",
        headers=headers("a"),
        json={"graph": {"nodes": [], "outputs": [{"name": "cleaned", "node": "main", "rules": []}]}},
    )
    assert branch_response.status_code == 200, branch_response.text
    branch_workflow = branch_response.json()["workflow"]
    assert client.post(f"/desktop/reusable-workflows/{branch_workflow['id']}/approve",
                       headers=headers("a"), json={"confirm": True}).status_code == 200
    endpoint = "/desktop/reusable-workflows/automatic-schedules"
    base = {
        "inputs": [{"kind": "vault", "path": source}],
        "interval_days": 1, "confirm": True,
    }
    upstream_response = client.post(endpoint, headers=headers("a"), json={
        **base, "workflow_id": branch_workflow["id"],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    })
    downstream_response = client.post(endpoint, headers=headers("a"), json={
        **base, "workflow_id": base_workflow["id"],
        "first_due": (datetime.now(timezone.utc) + timedelta(days=10)).isoformat(),
    })
    assert upstream_response.status_code == downstream_response.status_code == 200
    upstream = upstream_response.json()["schedule"]
    downstream = downstream_response.json()["schedule"]
    _make_automatic_schedule_due(upstream)
    successful = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert successful["last_result"]["status"] == "completed", successful
    assert successful["connection_outputs"] == ["cleaned"]
    connected = client.post(f"{endpoint}/connections", headers=headers("a"), json={
        "upstream_schedule_id": upstream["id"], "downstream_schedule_id": downstream["id"],
        "output_name": "cleaned", "confirm": True,
    })
    assert connected.status_code == 200, connected.text
    _make_automatic_schedule_due(connected.json()["upstream"])
    upstream_run = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert upstream_run["last_result"]["status"] == "completed"
    downstream_run = client.post(f"{endpoint}/tick", headers=headers("a")).json()["schedule"]
    assert downstream_run["last_result"]["status"] == "completed", downstream_run
    cycle = client.post(f"{endpoint}/connections", headers=headers("a"), json={
        "upstream_schedule_id": downstream["id"], "downstream_schedule_id": upstream["id"],
        "confirm": True,
    })
    assert cycle.status_code == 409 and "cycle" in cycle.json()["detail"]

