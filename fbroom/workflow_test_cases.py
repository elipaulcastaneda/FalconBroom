"""Bounded synthetic workflow fixtures and value-free result comparisons."""

import base64
import binascii

from . import strict_workbook, strict_workflow

MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_FILES = 50
MAX_CELLS = 20_000
FORMATS = {"csv", "tsv", "json", "parquet", "xlsx"}


def read_fixture(item):
    if not isinstance(item, dict) or set(item) - {"format", "content", "sheet_name"}:
        raise strict_workflow.WorkflowValidationError("Invalid test fixture.")
    kind, encoded, sheet = item.get("format"), item.get("content"), item.get("sheet_name")
    if kind not in FORMATS or not isinstance(encoded, str) or len(encoded) > (MAX_FILE_BYTES + 2) // 3 * 4:
        raise strict_workflow.WorkflowValidationError("A test file has an invalid format or exceeds 512 KiB.")
    if sheet is not None and (not isinstance(sheet, str) or not sheet or len(sheet) > 31):
        raise strict_workflow.WorkflowValidationError("Invalid test worksheet name.")
    if kind != "xlsx" and sheet is not None:
        raise strict_workflow.WorkflowValidationError("Only XLSX test files can select a worksheet.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise strict_workflow.WorkflowValidationError("A test file contains invalid encoded data.") from error
    if not raw or len(raw) > MAX_FILE_BYTES:
        raise strict_workflow.WorkflowValidationError("Each test file must contain at most 512 KiB.")
    if kind == "xlsx":
        table = strict_workbook.read_xlsx(raw, sheet)
    elif kind == "json":
        table = strict_workflow.read_json_records(raw)
    elif kind == "parquet":
        table = strict_workflow.read_parquet(raw)
    else:
        table = strict_workflow.read_csv(raw, delimiter="\t" if kind == "tsv" else ",")
    return raw, table


def validate_fixtures(files, additional_sheets=()):
    if not 2 <= len(files) <= MAX_FILES:
        raise strict_workflow.WorkflowValidationError(f"A test case needs 2 to {MAX_FILES} files.")
    total_bytes = total_cells = 0
    for index, item in enumerate(files):
        raw, table = read_fixture(item)
        total_bytes += len(raw)
        total_cells += (len(table.rows) + 1) * len(table.columns)
        if total_bytes > MAX_TOTAL_BYTES or total_cells > MAX_CELLS:
            raise strict_workflow.WorkflowValidationError("The test case exceeds its total file or cell limit.")
        if item["format"] == "xlsx" and index in {0, len(files) - 1}:
            for name in set(additional_sheets) - {item.get("sheet_name")}:
                sheet = strict_workbook.read_xlsx(raw, name)
                total_cells += (len(sheet.rows) + 1) * len(sheet.columns)
                if total_cells > MAX_CELLS:
                    raise strict_workflow.WorkflowValidationError("The test case exceeds its total file or cell limit.")


def compare_tables(expected, actual, label):
    """Report differences without returning fixture values."""
    result = {"table": label, "columns_match": expected.columns == actual.columns,
              "expected_rows": len(expected.rows), "actual_rows": len(actual.rows),
              "different_cells": 0, "sample_cells": []}
    for row_index, (expected_row, actual_row) in enumerate(zip(expected.rows, actual.rows), start=2):
        for column_index, (before, after) in enumerate(zip(expected_row, actual_row), start=1):
            if type(before) is not type(after) or before != after:
                result["different_cells"] += 1
                if len(result["sample_cells"]) < 20:
                    result["sample_cells"].append({"row": row_index, "column": column_index})
    result["passed"] = (result["columns_match"] and len(expected.rows) == len(actual.rows)
                        and result["different_cells"] == 0)
    return result
