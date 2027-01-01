"""Streaming CSV computations for an isolated automatic-workflow worker."""

import base64
import csv
import io
import json
import os
import sys

from . import strict_workflow, workflow_large_inputs


class _BoundedOutput:
    def __init__(self, limit):
        self.data = bytearray()
        self.limit = limit

    def write(self, text):
        encoded = text.encode("utf-8")
        if len(self.data) + len(encoded) > self.limit:
            raise strict_workflow.WorkflowValidationError(
                "Large CSV schedule output exceeds the current memory and storage budget."
            )
        self.data.extend(encoded)
        return len(text)


def process(stream, options):
    reader = csv.reader(stream, strict=True, delimiter=options["delimiter"])
    try:
        columns = next(reader)
        if not columns or any(not name.strip() for name in columns):
            raise strict_workflow.WorkflowValidationError("Every column must have a non-empty header.")
        if len(columns) > 200:
            raise strict_workflow.WorkflowValidationError("The CSV file has too many columns.")
        if len(set(columns)) != len(columns):
            raise strict_workflow.WorkflowValidationError("The CSV file contains duplicate column names.")
        if sum(len(name.encode("utf-8")) for name in columns) > 1024 * 1024:
            raise strict_workflow.WorkflowValidationError("The CSV headers exceed the large-input limit.")
        expected = options.get("expected_columns")
        mapping = options.get("mapping") or {}
        if expected is None:
            mapped = list(columns)
        else:
            if set(mapping) - set(expected):
                raise strict_workflow.WorkflowValidationError("Column mapping contains an unknown workflow column")
            selected = {column: mapping.get(column, column) for column in expected}
            missing = [column for column, actual in selected.items() if actual not in columns]
            if missing:
                raise strict_workflow.WorkflowValidationError(f"Map the required columns: {', '.join(missing)}")
            if len(set(selected.values())) != len(selected):
                raise strict_workflow.WorkflowValidationError("Each workflow column must use a different input column")
            reverse = {actual: column for column, actual in selected.items()}
            mapped = [reverse.get(column, column) for column in columns]
            if len(set(mapped)) != len(mapped):
                raise strict_workflow.WorkflowValidationError("Column mapping would create duplicate output names")
        steps = options.get("steps") or []
        workflow_large_inputs.validate_workflow({"steps": steps}, [{"kind": "local"}])
        checked = strict_workflow.validate_steps(steps, mapped)
        plans = []
        current = mapped
        results = []
        for step in checked:
            action, names, params = step["action"], step["columns"], step["params"]
            indices = [current.index(name) for name in names]
            keep = [index for index, name in enumerate(current) if name not in names] if action == "drop_column" else None
            plans.append((action, indices, params, keep))
            results.append({"action": action, "rows_before": 0, "rows_after": 0, "changed": 0})
            current = step["columns_after"]
        output = _BoundedOutput(options.get("max_output_bytes", workflow_large_inputs.MAX_OUTPUT_BYTES))
        writer = csv.writer(output, lineterminator="\n")
        if options.get("output"):
            writer.writerow(current)
        input_rows = output_rows = 0
        for row in reader:
            if len(row) != len(columns):
                raise strict_workflow.WorkflowValidationError(
                    f"CSV record ending on line {reader.line_num} has {len(row)} fields; expected {len(columns)}."
                )
            input_rows += 1
            if input_rows > 100_000 or input_rows * len(columns) > workflow_large_inputs.MAX_CELLS:
                raise strict_workflow.WorkflowValidationError("The CSV file has too many rows or cells.")
            for index, (action, indices, params, keep) in enumerate(plans):
                result = results[index]
                result["rows_before"] += 1
                removed = False
                if action == "normalize":
                    for column_index in indices:
                        value = row[column_index].strip()
                        if value != row[column_index]:
                            row[column_index] = value
                            result["changed"] += 1
                elif action == "drop_column":
                    row = [row[column_index] for column_index in keep]
                elif action == "delete_row":
                    removed = result["rows_before"] == params["row"] - 1
                elif action == "delete_rows_where":
                    removed = row[indices[0]] == params["equals"]
                if removed:
                    result["changed"] += 1
                    break
                result["rows_after"] += 1
            else:
                output_rows += 1
                if options.get("output"):
                    writer.writerow(row)
        for plan, result in zip(plans, results):
            if plan[0] == "delete_row" and not result["changed"]:
                raise strict_workflow.WorkflowValidationError(
                    f"Worksheet row {plan[2]['row']} is not present in this input."
                )
        return {
            "input_columns": columns, "output_columns": current, "input_rows": input_rows,
            "output_rows": output_rows, "steps": results,
            "content": base64.b64encode(output.data).decode("ascii") if options.get("output") else None,
        }
    except StopIteration as error:
        raise strict_workflow.WorkflowValidationError("The CSV file is empty.") from error
    except UnicodeDecodeError as error:
        raise strict_workflow.WorkflowValidationError("The CSV file must use UTF-8 encoding.") from error
    except csv.Error as error:
        raise strict_workflow.WorkflowValidationError(f"The CSV file is malformed near line {reader.line_num}.") from error


def main():
    print(json.dumps({"ready": os.getpid()}), flush=True)
    try:
        options = json.loads(sys.stdin.buffer.readline(1024 * 1024))
        with io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8-sig", newline="") as stream:
            result = process(stream, options)
        print(json.dumps({"result": result}, ensure_ascii=True), flush=True)
    except strict_workflow.WorkflowValidationError as error:
        print(json.dumps({"error": str(error)}), flush=True)
        return 2
    return 0
