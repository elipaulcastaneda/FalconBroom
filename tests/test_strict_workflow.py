import io

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from fbroom.strict_workflow import (
    WorkflowValidationError,
    apply_steps,
    join_tables,
    output_columns,
    read_csv,
    read_json_records,
    read_parquet,
    write_csv,
)


@pytest.mark.parametrize("data", [
    b"[]", b'[{"id":1},]', b'[{"id":1},{"other":2}]',
    b'[{"id":1,"id":2}]', b'[{"id":{"nested":1}}]', b'[{"id":NaN}]',
])
def test_json_rejects_ambiguous_or_nested_records(data):
    with pytest.raises(WorkflowValidationError):
        read_json_records(data)


def test_parquet_rejects_nested_types_and_converts_supported_scalars():
    stream = io.BytesIO()
    pq.write_table(pa.table({"id": [1], "active": [True]}), stream)
    assert read_parquet(stream.getvalue()).rows == [["1", "true"]]
    stream = io.BytesIO()
    pq.write_table(pa.table({"id": [[1, 2]]}), stream)
    with pytest.raises(WorkflowValidationError, match="nested"):
        read_parquet(stream.getvalue())


def test_steps_run_in_order_without_changing_original_table():
    source = read_csv(b"name,id\n Alice ,001\nalice,001\nBob,002\n")
    steps = [
        {"action": "normalize", "column": "name", "params": {"case": "lower"}},
        {"action": "deduplicate", "column": ["name", "id"], "params": {}},
        {"action": "rename", "column": "name", "params": {"new_name": "customer"}},
        {"action": "drop_column", "column": "id", "params": {}},
    ]

    output, results = apply_steps(source, steps)

    assert write_csv(output) == b"customer\nalice\nbob\n"
    assert source.rows[0] == [" Alice ", "001"]
    assert results[0]["changed"] == 2
    assert results[1]["rows_before"] == 3
    assert results[1]["rows_after"] == 2


def test_empty_steps_preserve_data_and_columns_without_aliasing():
    source = read_csv(b"name,id\n Alice ,001\n")
    output, results = apply_steps(source, [])
    assert output_columns([], source.columns) == ["name", "id"]
    assert results == []
    assert write_csv(output) == b"name,id\n Alice ,001\n"
    output.rows[0][0] = "changed"
    assert source.rows == [[" Alice ", "001"]]
    with pytest.raises(WorkflowValidationError, match="list"):
        output_columns(None, source.columns)


def test_row_deletion_is_exact_and_rejects_missing_positions():
    source = read_csv(b"name,id\nAlice,1\nalice,2\nBob,3\n")
    output, results = apply_steps(source, [
        {"action": "delete_rows_where", "column": "name", "params": {"equals": "alice"}},
        {"action": "delete_row", "column": None, "params": {"row": 3}},
    ])
    assert output.rows == [["Alice", "1"]]
    assert [item["changed"] for item in results] == [1, 1]
    with pytest.raises(WorkflowValidationError, match="not present"):
        apply_steps(source, [{"action": "delete_row", "column": None, "params": {"row": 9}}])
    with pytest.raises(WorkflowValidationError):
        apply_steps(source, [{"action": "delete_row", "column": None, "params": {"row": True}}])


def test_insertions_are_blank_and_validate_positions_and_headers():
    source = read_csv(b"name,id\nAlice,1\nBob,2\n")
    output, _ = apply_steps(source, [
        {"action": "insert_column", "column": None, "params": {"position": 2, "new_name": "note"}},
        {"action": "insert_row", "column": None, "params": {"row": 3}},
    ])
    assert output.columns == ["name", "note", "id"]
    assert output.rows == [["Alice", None, "1"], [None, None, None], ["Bob", None, "2"]]
    with pytest.raises(WorkflowValidationError):
        apply_steps(source, [{"action": "insert_row", "column": None, "params": {"row": 10}}])
    with pytest.raises(WorkflowValidationError):
        apply_steps(source, [{"action": "insert_column", "column": None, "params": {"position": 1, "new_name": "id"}}])


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"name,name\nAlice,Bob\n",
        b"name,\nAlice,Bob\n",
        b"name,id\nAlice\n",
        b'name,id\n"unclosed,1\n',
        b"name\n\xff\n",
    ],
)
def test_rejects_malformed_or_ambiguous_csv(data):
    with pytest.raises(WorkflowValidationError):
        read_csv(data)


@pytest.mark.parametrize(
    "steps",
    [
        [{"action": "join", "column": None, "params": {}}],
        [{"action": [], "column": None, "params": {}}],
        [{"action": "normalize", "column": "missing", "params": {"case": "lower"}}],
        [{"action": "normalize", "column": "name", "params": {"case": "lower", "unicode": True}}],
        [{"action": "normalize", "column": "name", "params": {"case": "unknown"}}],
        [{"action": "normalize", "column": "name", "params": {"case": []}}],
        [{"action": "rename", "column": "name", "params": {"new_name": "id"}}],
        [{"action": "drop_column", "column": ["name", "id"], "params": {}}],
        [
            {"action": "drop_column", "column": "name", "params": {}},
            {"action": "normalize", "column": "name", "params": {"case": "upper"}},
        ],
    ],
)
def test_rejects_unsupported_or_invalid_steps_before_execution(steps):
    source = read_csv(b"name,id\nAlice,001\n")
    with pytest.raises(WorkflowValidationError):
        apply_steps(source, steps)
    assert source.rows == [["Alice", "001"]]


def test_input_limits_are_enforced():
    with pytest.raises(WorkflowValidationError, match="size"):
        read_csv(b"name\nalice\n", max_bytes=4)
    with pytest.raises(WorkflowValidationError, match="rows"):
        read_csv(b"name\nalice\nbob\n", max_rows=1)
    with pytest.raises(WorkflowValidationError, match="columns"):
        read_csv(b"name,id\n", max_columns=1)


def test_join_uses_exact_keys_and_keeps_unmatched_left_rows():
    left = read_csv(b"id,name\n001,A\n002,B\n,Unknown\n")
    right = read_csv(b"id,region\n001,West\n003,East\n")
    output, summary = join_tables(left, right, "id", "id", "left")
    assert output.columns == ["id", "name", "right.id", "right.region"]
    assert output.rows == [["001", "A", "001", "West"], ["002", "B", "", ""], ["", "Unknown", "", ""]]
    assert summary["matched_rows"] == 1 and summary["unmatched_rows"] == 2
    assert join_tables(left, right, "id", "id", "inner")[0].rows == [["001", "A", "001", "West"]]


@pytest.mark.parametrize("right", [b"id\n1\n1\n", b"id,other\n,foo\n"])
def test_join_rejects_ambiguous_right_keys(right):
    with pytest.raises(WorkflowValidationError):
        join_tables(read_csv(b"id\n1\n"), read_csv(right), "id", "id", "left")


def test_join_rejects_output_amplification():
    left = read_csv(("id\n" + "1\n" * 1100).encode())
    right = read_csv(("id,value\n1," + "x" * 20000 + "\n").encode())
    with pytest.raises(WorkflowValidationError, match="result exceeds"):
        join_tables(left, right, "id", "id", "left")
