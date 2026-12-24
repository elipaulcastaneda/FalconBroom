"""Strict, side-effect-free CSV processing for reusable workflows.

This module deliberately supports only a small subset of cleaning steps.
Unsupported actions and parameters are rejected instead of being ignored.
"""

import csv
import io
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal


class WorkflowValidationError(ValueError):
    """A workflow or its input cannot be processed safely."""


@dataclass
class WorkflowTable:
    columns: list[str]
    rows: list[list[Any]]
    row_ids: list[int | None] | None = None
    column_ids: list[int | None] | None = None
    structural_edits: list["WorkflowStructuralEdit"] | None = None


@dataclass(frozen=True)
class WorkflowStructuralEdit:
    axis: Literal["row", "column"]
    action: Literal["insert", "delete"]
    positions: tuple[int, ...]


@dataclass(frozen=True)
class WorkflowFormula:
    expression: str


def text_value(value: Any) -> str:
    if isinstance(value, WorkflowFormula):
        raise WorkflowValidationError("Formula cells cannot be used as text values.")
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        if isinstance(value, float) and not math.isfinite(value):
            raise WorkflowValidationError("Inputs cannot contain non-finite numbers.")
        if isinstance(value, Decimal) and not value.is_finite():
            raise WorkflowValidationError("Inputs cannot contain non-finite numbers.")
        return str(value)
    raise WorkflowValidationError("This value cannot be converted safely to text.")


def text_table(table: WorkflowTable) -> WorkflowTable:
    rows = []
    for row in table.rows:
        converted = []
        for value in row:
            if isinstance(value, WorkflowFormula):
                raise WorkflowValidationError("XLSX join inputs cannot contain formula cells in the selected sheet.")
            converted.append(text_value(value))
        rows.append(converted)
    return WorkflowTable(columns=table.columns, rows=rows)


def read_json_records(data: bytes) -> WorkflowTable:
    if len(data) > 20 * 1024 * 1024:
        raise WorkflowValidationError("The JSON file exceeds the supported size.")

    def object_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise WorkflowValidationError("A JSON record contains duplicate field names.")
            result[key] = value
        return result

    def invalid_constant(value):
        raise WorkflowValidationError(f"JSON contains unsupported number {value}.")

    decoder = json.JSONDecoder(object_pairs_hook=object_pairs, parse_float=Decimal, parse_constant=invalid_constant)
    try:
        text = data.decode("utf-8-sig")
        whitespace = json.decoder.WHITESPACE.match
        position = whitespace(text, 0).end()
        if position >= len(text) or text[position] != "[":
            raise WorkflowValidationError("JSON inputs must be an array of flat records.")
        position += 1
        rows = []
        columns = None
        while True:
            position = whitespace(text, position).end()
            if position < len(text) and text[position] == "]":
                position = whitespace(text, position + 1).end()
                if position != len(text) or columns is None:
                    raise WorkflowValidationError("JSON must contain at least one record and no trailing data.")
                break
            record, position = decoder.raw_decode(text, position)
            if not isinstance(record, dict) or not record or any(not key.strip() for key in record):
                raise WorkflowValidationError("Each JSON record must have non-empty field names.")
            if columns is None:
                columns = list(record)
                if len(columns) > 200:
                    raise WorkflowValidationError("The JSON file has too many columns.")
            if set(record) != set(columns):
                raise WorkflowValidationError("Every JSON record must have the same fields.")
            if any(not isinstance(value, (str, int, float, bool, Decimal, type(None))) for value in record.values()):
                raise WorkflowValidationError("Nested JSON values are not supported.")
            rows.append([record[column] for column in columns])
            if len(rows) > 100_000:
                raise WorkflowValidationError("The JSON file has too many rows.")
            position = whitespace(text, position).end()
            if position >= len(text):
                raise WorkflowValidationError("The JSON array is incomplete.")
            if text[position] == ",":
                position += 1
                position = whitespace(text, position).end()
                if position >= len(text) or text[position] == "]":
                    raise WorkflowValidationError("The JSON array has a trailing comma.")
            elif text[position] != "]":
                raise WorkflowValidationError("The JSON array is malformed.")
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as error:
        if isinstance(error, WorkflowValidationError):
            raise
        raise WorkflowValidationError("The JSON file is malformed or unsupported.") from error
    return text_table(WorkflowTable(columns=columns, rows=rows))


def read_parquet(data: bytes) -> WorkflowTable:
    import pyarrow as pa
    import pyarrow.parquet as pq

    if len(data) > 20 * 1024 * 1024:
        raise WorkflowValidationError("The Parquet file exceeds the supported size.")
    try:
        source = pq.ParquetFile(io.BytesIO(data))
        meta = source.metadata
        columns = source.schema_arrow.names
        if not columns or len(columns) > 200 or len(set(columns)) != len(columns) or any(not name.strip() for name in columns):
            raise WorkflowValidationError("The Parquet file has invalid column names.")
        if meta.num_rows < 0 or meta.num_rows > 100_000 or meta.num_rows * len(columns) > 1_000_000:
            raise WorkflowValidationError("The Parquet file has too many rows or cells.")
        sizes = [meta.row_group(i).column(j).total_uncompressed_size for i in range(meta.num_row_groups)
                 for j in range(meta.row_group(i).num_columns)]
        if any(size < 0 for size in sizes) or sum(sizes) > 64 * 1024 * 1024:
            raise WorkflowValidationError("The expanded Parquet file exceeds the supported size.")
        for field in source.schema_arrow:
            kind = field.type
            if not (pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_boolean(kind)
                    or pa.types.is_integer(kind) or pa.types.is_floating(kind) or pa.types.is_decimal(kind)
                    or pa.types.is_date(kind) or pa.types.is_time(kind) or pa.types.is_timestamp(kind)):
                raise WorkflowValidationError("The Parquet file contains unsupported or nested types.")
        rows = []
        for batch in source.iter_batches(batch_size=4096):
            if len(rows) + batch.num_rows > meta.num_rows:
                raise WorkflowValidationError("The Parquet file contains inconsistent row counts.")
            values = [column.to_pylist() for column in batch.columns]
            rows.extend(map(list, zip(*values)))
        if len(rows) != meta.num_rows:
            raise WorkflowValidationError("The Parquet file contains inconsistent row counts.")
    except (pa.ArrowException, OSError, ValueError) as error:
        if isinstance(error, WorkflowValidationError):
            raise
        raise WorkflowValidationError("The Parquet file is malformed or unsupported.") from error
    return text_table(WorkflowTable(columns=columns, rows=rows))


def read_csv(data: bytes, *, max_bytes: int = 20 * 1024 * 1024,
             max_rows: int = 100_000, max_columns: int = 200,
             delimiter: str = ",", max_cells: int | None = None) -> WorkflowTable:
    if len(data) > max_bytes:
        raise WorkflowValidationError("The CSV file exceeds the supported size.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise WorkflowValidationError("The CSV file must use UTF-8 encoding.") from error

    reader = csv.reader(io.StringIO(text, newline=""), strict=True, delimiter=delimiter)
    try:
        columns = next(reader)
        if not columns or any(not name.strip() for name in columns):
            raise WorkflowValidationError("Every column must have a non-empty header.")
        if len(columns) > max_columns:
            raise WorkflowValidationError("The CSV file has too many columns.")
        if len(set(columns)) != len(columns):
            raise WorkflowValidationError("The CSV file contains duplicate column names.")
        rows = []
        for row in reader:
            if len(row) != len(columns):
                raise WorkflowValidationError(
                    f"CSV record ending on line {reader.line_num} has {len(row)} fields; "
                    f"expected {len(columns)}."
                )
            if len(rows) >= max_rows:
                raise WorkflowValidationError("The CSV file has too many rows.")
            if max_cells is not None and (len(rows) + 1) * len(columns) > max_cells:
                raise WorkflowValidationError("The CSV file has too many cells.")
            rows.append(row)
    except StopIteration as error:
        raise WorkflowValidationError("The CSV file is empty.") from error
    except csv.Error as error:
        raise WorkflowValidationError(f"The CSV file is malformed near line {reader.line_num}.") from error
    return WorkflowTable(columns=columns, rows=rows)


def _column_names(value: Any, *, optional: bool = False) -> list[str]:
    if value is None and optional:
        return []
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not names or any(
        not isinstance(name, str) or not name.strip() for name in names
    ):
        raise WorkflowValidationError("A step must identify valid column names.")
    if len(set(names)) != len(names):
        raise WorkflowValidationError("A step cannot repeat a column.")
    return names


def validate_steps(steps: Any, input_columns: list[str]) -> list[dict]:
    if not isinstance(steps, list):
        raise WorkflowValidationError("Workflow steps must be a list.")
    if len(steps) > 100:
        raise WorkflowValidationError("The workflow has too many steps.")
    columns = list(input_columns)
    checked = []
    pivoted = False
    basic_actions = {"normalize", "deduplicate", "drop_column", "rename", "delete_row", "delete_rows_where", "insert_row", "insert_column"}
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or set(step) - {"action", "column", "params"}:
            raise WorkflowValidationError(f"Step {index} has an invalid shape.")
        if (index > 1 and step.get("action") == "conditional" and step.get("column") is None
                and isinstance(step.get("params"), dict) and "action_text" in step["params"]
                and isinstance(steps[index - 2], dict) and isinstance(steps[index - 2].get("params"), dict)
                and "condition" in steps[index - 2]["params"]
                and steps[index - 2]["params"]["condition"] == step["params"].get("condition")):
            raise WorkflowValidationError(f"Step {index} follows an expanded conditional action that cannot be imported safely.")
        if step.get("action") == "conditional":
            from . import workflow_source_actions
            step = workflow_source_actions.source_conditional(step, columns, index)
        action = step.get("action")
        if not isinstance(action, str):
            raise WorkflowValidationError(f"Step {index} uses an unsupported action: {action!r}.")
        if action not in basic_actions:
            from . import strict_transforms
            if action not in strict_transforms.ACTIONS:
                raise WorkflowValidationError(f"Step {index} uses an unsupported action: {action!r}.")
        if pivoted:
            raise WorkflowValidationError(f"Step {index} cannot follow a pivot; the pivot must be the last step.")
        params = step.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise WorkflowValidationError(f"Step {index} has invalid parameters.")
        names = _column_names(step.get("column"), optional=action in {"deduplicate", "delete_row", "insert_row", "insert_column", "calculate"})
        missing = [name for name in names if name not in columns]
        if missing:
            raise WorkflowValidationError(f"Step {index} references missing columns: {', '.join(missing)}.")
        if action == "normalize":
            case = params.get("case", "lower")
            if set(params) - {"case"} or not isinstance(case, str) or case not in {
                "lower", "upper", "trim", "title", "capitalize"
            }:
                raise WorkflowValidationError(f"Step {index} has unsupported normalization settings.")
        elif action == "rename":
            new_name = params.get("new_name")
            if set(params) != {"new_name"} or len(names) != 1 or not isinstance(new_name, str) or not new_name.strip():
                raise WorkflowValidationError(f"Step {index} needs one column and a valid new name.")
            if new_name in columns and new_name != names[0]:
                raise WorkflowValidationError(f"Step {index} would create a duplicate column.")
            columns[columns.index(names[0])] = new_name
        elif action == "delete_row":
            if names or set(params) != {"row"} or type(params["row"]) is not int or not 2 <= params["row"] <= 100_001:
                raise WorkflowValidationError(f"Step {index} needs a worksheet row number of at least 2.")
        elif action == "delete_rows_where":
            if (len(names) != 1 or set(params) != {"equals"} or not isinstance(params["equals"], str)
                    or len(params["equals"]) > 10_000):
                raise WorkflowValidationError(f"Step {index} needs one column and an exact text value.")
        elif action == "insert_row":
            if names or set(params) != {"row"} or type(params["row"]) is not int or not 2 <= params["row"] <= 100_002:
                raise WorkflowValidationError(f"Step {index} needs an insertion row number of at least 2.")
        elif action == "insert_column":
            if (names or set(params) != {"position", "new_name"} or type(params["position"]) is not int
                    or not 1 <= params["position"] <= len(columns) + 1
                    or not isinstance(params["new_name"], str) or not params["new_name"].strip()
                    or params["new_name"] in columns or len(columns) >= 200):
                raise WorkflowValidationError(f"Step {index} needs a valid column position and unique header.")
            columns.insert(params["position"] - 1, params["new_name"])
        elif action not in basic_actions:
            columns = strict_transforms.validate(action, index, names, params, columns)
            pivoted = action == "pivot"
        elif params:
            raise WorkflowValidationError(f"Step {index} has unsupported parameters.")
        if action == "drop_column":
            if len(names) >= len(columns):
                raise WorkflowValidationError(f"Step {index} would remove every column.")
            columns = [column for column in columns if column not in names]
        checked.append({"action": action, "columns": names, "params": dict(params), "columns_after": list(columns)})
    return checked


def output_columns(steps: Any, input_columns: list[str]) -> list[str]:
    checked = validate_steps(steps, input_columns)
    return checked[-1]["columns_after"] if checked else list(input_columns)


def apply_steps(table: WorkflowTable, steps: Any) -> tuple[WorkflowTable, list[dict]]:
    from . import strict_transforms, workflow_source_actions

    checked = validate_steps(steps, table.columns)
    columns = list(table.columns)
    rows = [list(row) for row in table.rows]
    row_ids = list(table.row_ids) if table.row_ids is not None else None
    column_ids = list(table.column_ids) if table.column_ids is not None else None
    structural_edits = list(table.structural_edits or []) if row_ids is not None and column_ids is not None else None
    if row_ids is not None and len(row_ids) != len(rows):
        raise WorkflowValidationError("The input table contains invalid row identities.")
    if column_ids is not None and len(column_ids) != len(columns):
        raise WorkflowValidationError("The input table contains invalid column identities.")
    if any(len(row) != len(columns) for row in rows):
        raise WorkflowValidationError("The input table contains a malformed row.")
    results = []
    for step in checked:
        action, names, params = step["action"], step["columns"], step["params"]
        before_count = len(rows)
        changed = 0
        if action == "normalize":
            case = params.get("case", "lower")
            indices = [columns.index(name) for name in names]
            for row in rows:
                for index in indices:
                    old = row[index]
                    if old is None:
                        continue
                    if not isinstance(old, str):
                        raise WorkflowValidationError(
                            f"Normalization requires text or empty cells in column {columns[index]!r}."
                        )
                    value = old.strip()
                    if case != "trim":
                        value = getattr(value, case)()
                    if value != old:
                        row[index] = value
                        changed += 1
        elif action == "deduplicate":
            indices = [columns.index(name) for name in names] if names else list(range(len(columns)))
            seen = set()
            unique = []
            unique_ids = [] if row_ids is not None else None
            removed = []
            for index, row in enumerate(rows):
                key = tuple((bool if isinstance(row[index], bool) else type(row[index]), row[index]) for index in indices)
                if key not in seen:
                    seen.add(key)
                    unique.append(row)
                    if unique_ids is not None:
                        unique_ids.append(row_ids[index])
                else:
                    removed.append(index + 2)
            rows = unique
            row_ids = unique_ids
            changed = before_count - len(rows)
            if removed and structural_edits is not None:
                structural_edits.append(WorkflowStructuralEdit("row", "delete", tuple(removed)))
        elif action == "delete_row":
            row_index = params["row"] - 2
            if row_index >= len(rows):
                raise WorkflowValidationError(f"Worksheet row {params['row']} is not present in this input.")
            rows.pop(row_index)
            if row_ids is not None:
                row_ids.pop(row_index)
            if structural_edits is not None:
                structural_edits.append(WorkflowStructuralEdit("row", "delete", (params["row"],)))
            changed = 1
        elif action == "delete_rows_where":
            index = columns.index(names[0])
            keep = [row_index for row_index, row in enumerate(rows) if text_value(row[index]) != params["equals"]]
            if structural_edits is not None and len(keep) != len(rows):
                kept = set(keep)
                removed = tuple(row_index + 2 for row_index in range(len(rows)) if row_index not in kept)
                structural_edits.append(WorkflowStructuralEdit("row", "delete", removed))
            rows = [rows[row_index] for row_index in keep]
            if row_ids is not None:
                row_ids = [row_ids[row_index] for row_index in keep]
            changed = before_count - len(rows)
        elif action == "insert_row":
            row_index = params["row"] - 2
            if row_index > len(rows) or len(rows) >= 100_000:
                raise WorkflowValidationError(f"Worksheet row {params['row']} is not a valid insertion position.")
            rows.insert(row_index, [None] * len(columns))
            if row_ids is not None:
                row_ids.insert(row_index, None)
            if structural_edits is not None:
                structural_edits.append(WorkflowStructuralEdit("row", "insert", (params["row"],)))
            changed = 1
        elif action == "insert_column":
            index = params["position"] - 1
            columns.insert(index, params["new_name"])
            for row in rows:
                row.insert(index, None)
            if column_ids is not None:
                column_ids.insert(index, None)
            if structural_edits is not None:
                structural_edits.append(WorkflowStructuralEdit("column", "insert", (params["position"],)))
            changed = 1
        elif action in strict_transforms.ACTIONS:
            if row_ids is not None or column_ids is not None:
                if action not in workflow_source_actions.ACTIONS:
                    raise WorkflowValidationError("This transformation is not available for XLSX workbooks.")
                columns, rows, changed = workflow_source_actions.apply_workbook(action, names, params, columns, rows)
            else:
                columns, rows, changed = strict_transforms.apply(action, names, params, columns, rows)
        elif action == "rename":
            columns[columns.index(names[0])] = params["new_name"]
        elif action == "drop_column":
            keep = [index for index, name in enumerate(columns) if name not in names]
            if structural_edits is not None:
                removed = tuple(index + 1 for index, name in enumerate(columns) if name in names)
                structural_edits.append(WorkflowStructuralEdit("column", "delete", removed))
            columns = [columns[index] for index in keep]
            rows = [[row[index] for index in keep] for row in rows]
            if column_ids is not None:
                column_ids = [column_ids[index] for index in keep]
        results.append({
            "action": action,
            "rows_before": before_count,
            "rows_after": len(rows),
            "changed": changed,
        })
    return WorkflowTable(columns=columns, rows=rows, row_ids=row_ids, column_ids=column_ids,
                         structural_edits=structural_edits), results


def write_csv(table: WorkflowTable) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(table.columns)
    writer.writerows(table.rows)
    return output.getvalue().encode("utf-8")


def join_tables(left: WorkflowTable, right: WorkflowTable, left_key: str,
                right_key: str, join_type: str, *, right_prefix: str = "right.") -> tuple[WorkflowTable, dict]:
    if join_type not in {"inner", "left"}:
        raise WorkflowValidationError("Choose an inner or left join.")
    if left_key not in left.columns or right_key not in right.columns:
        raise WorkflowValidationError("Choose an existing join key from each input.")
    if len(left.columns) + len(right.columns) > 200:
        raise WorkflowValidationError("The joined result would have too many columns.")
    right_names = [f"{right_prefix}{column}" for column in right.columns]
    columns = left.columns + right_names
    if len(set(columns)) != len(columns):
        raise WorkflowValidationError("The joined result would have duplicate column names.")
    right_index = right.columns.index(right_key)
    left_index = left.columns.index(left_key)
    lookup = {}
    for row in right.rows:
        key = row[right_index]
        if not key:
            raise WorkflowValidationError("The right join key contains an empty value.")
        if key in lookup:
            raise WorkflowValidationError("The right join key must be unique.")
        lookup[key] = row
    rows = []
    matched = 0
    encoded_size = len(write_csv(WorkflowTable(columns, [])))
    row_buffer = io.StringIO(newline="")
    writer = csv.writer(row_buffer, lineterminator="\n")
    for row in left.rows:
        match = lookup.get(row[left_index]) if row[left_index] else None
        if match is not None:
            matched += 1
            joined = row + match
        elif join_type == "left":
            joined = row + [""] * len(right.columns)
        else:
            continue
        row_buffer.seek(0)
        row_buffer.truncate()
        writer.writerow(joined)
        encoded_size += len(row_buffer.getvalue().encode("utf-8"))
        if encoded_size > 20 * 1024 * 1024:
            raise WorkflowValidationError("The joined result exceeds the supported size.")
        rows.append(joined)
    return WorkflowTable(columns=columns, rows=rows), {
        "action": "join", "rows_before": len(left.rows), "rows_after": len(rows),
        "changed": matched, "matched_rows": matched, "unmatched_rows": len(left.rows) - matched,
        "output_bytes": encoded_size,
    }
