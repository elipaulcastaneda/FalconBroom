"""Bounded tabular transformations for reusable workflows.

Every action is deterministic, local and side-effect free. Settings are validated
strictly, results are text, and limits keep memory use predictable. These actions
reshape tables, so they are not available for XLSX workbook preservation.
"""

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Any

from .strict_workflow import WorkflowValidationError, text_value
from . import workflow_source_actions

ACTIONS = {"filter_rows", "replace", "replace_values", "split_column", "merge_columns", "calculate",
           "group_summarize", "pivot"} | workflow_source_actions.ACTIONS
MAX_COLUMNS = 200
MAX_PIVOT_VALUES = 50
_TEXT_OPS = {"equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with"}
_NUMBER_OPS = {"greater_than", "less_than", "at_least", "at_most"}
_EMPTY_OPS = {"is_empty", "not_empty"}
_FUNCTIONS = {"count", "sum", "average", "min", "max"}
_ARITHMETIC = {"add", "subtract", "multiply", "divide"}


def _bad(index: int, message: str):
    return WorkflowValidationError(f"Step {index} {message}")


def _name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 200


def _number(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise WorkflowValidationError(f"{label} must be a number.")
    text = str(value).strip()
    if not text or len(text) > 60:
        raise WorkflowValidationError(f"{label} must be a number.")
    try:
        number = Decimal(text)
    except InvalidOperation as error:
        raise WorkflowValidationError(f"{label} must be a number.") from error
    if not number.is_finite() or abs(number) > Decimal("1e30"):
        raise WorkflowValidationError(f"{label} must be a finite number below 1e30.")
    return number


def _check_keys(index, params, required, optional=()):
    if set(params) - set(required) - set(optional) or any(key not in params for key in required):
        raise _bad(index, "has unsupported or missing settings.")


def _new_names(index, names, taken):
    if (any(not _name(name) for name in names) or len(set(names)) != len(names)
            or any(name in taken for name in names)):
        raise _bad(index, "needs unique, non-empty new column names that are not already used.")


def _bool(index, params, key, default):
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise _bad(index, f"setting {key} must be true or false.")
    return value


def _aggregation_specs(index, specs, forbidden):
    if not isinstance(specs, list) or not 1 <= len(specs) <= 20:
        raise _bad(index, "needs 1 to 20 summaries.")
    clean = []
    for spec in specs:
        if (not isinstance(spec, dict) or set(spec) - {"function", "column", "new_name"}
                or spec.get("function") not in _FUNCTIONS or not _name(spec.get("new_name"))):
            raise _bad(index, "has an invalid summary.")
        column = spec.get("column")
        if spec["function"] == "count":
            if column is not None:
                raise _bad(index, "count summaries do not take a column.")
        elif not isinstance(column, str) or column in forbidden:
            raise _bad(index, "has a summary column that is missing or already used for grouping.")
        clean.append({"function": spec["function"], "column": column, "new_name": spec["new_name"]})
    return clean


def validate(action: str, index: int, names: list[str], params: dict, columns: list[str]) -> list[str]:
    """Validate one step and return the resulting column list."""
    if action in workflow_source_actions.ACTIONS:
        return workflow_source_actions.validate(action, index, names, params, columns)
    if action == "filter_rows":
        _check_keys(index, params, {"op"}, {"value", "values", "mode", "ignore_case"})
        op = params["op"]
        if len(names) != 1:
            raise _bad(index, "needs one column.")
        if params.get("mode", "keep") not in {"keep", "remove"}:
            raise _bad(index, "mode must be keep or remove.")
        _bool(index, params, "ignore_case", False)
        if op in _TEXT_OPS:
            if set(params) & {"values"} or not isinstance(params.get("value"), str) or len(params["value"]) > 10_000:
                raise _bad(index, "needs a text value.")
        elif op in _NUMBER_OPS:
            if "values" in params:
                raise _bad(index, "needs one number.")
            _number(params.get("value"), f"Step {index} value")
        elif op in _EMPTY_OPS:
            if set(params) & {"value", "values"}:
                raise _bad(index, "does not take a value.")
        elif op == "in_list":
            values = params.get("values")
            if "value" in params or not isinstance(values, list) or not 1 <= len(values) <= 100 or any(
                    not isinstance(item, str) or len(item) > 1000 for item in values):
                raise _bad(index, "needs a list of 1 to 100 text values.")
        else:
            raise _bad(index, "uses an unsupported filter.")
        return list(columns)
    if action == "replace":
        _check_keys(index, params, {"old", "new"})
        if (len(names) != 1 or not isinstance(params["old"], str) or len(params["old"]) > 1000
                or not isinstance(params["new"], str) or len(params["new"]) > 10_000):
            raise _bad(index, "needs one column and valid literal replacement text.")
        return list(columns)
    if action == "replace_values":
        _check_keys(index, params, {"find", "replace"}, {"match", "ignore_case"})
        match = params.get("match", "exact")
        if (match not in {"exact", "contains"} or not isinstance(params["find"], str) or len(params["find"]) > 1000
                or not isinstance(params["replace"], str) or len(params["replace"]) > 10_000
                or (match == "contains" and not params["find"])):
            raise _bad(index, "has invalid replacement settings.")
        _bool(index, params, "ignore_case", False)
        return list(columns)
    if action == "split_column":
        _check_keys(index, params, {"delimiter", "new_names"}, {"keep_original"})
        keep = _bool(index, params, "keep_original", False)
        delimiter, new_names = params["delimiter"], params["new_names"]
        if len(names) != 1 or not isinstance(delimiter, str) or not 1 <= len(delimiter) <= 20:
            raise _bad(index, "needs one column and a delimiter of 1 to 20 characters.")
        if not isinstance(new_names, list) or not 2 <= len(new_names) <= 10:
            raise _bad(index, "needs 2 to 10 new column names.")
        taken = set(columns) if keep else set(columns) - {names[0]}
        _new_names(index, new_names, taken)
        position = columns.index(names[0])
        if keep:
            result = columns[:position + 1] + new_names + columns[position + 1:]
        else:
            result = columns[:position] + new_names + columns[position + 1:]
        if len(result) > MAX_COLUMNS:
            raise _bad(index, "would create too many columns.")
        return result
    if action == "merge_columns":
        _check_keys(index, params, {"new_name"}, {"separator", "keep_originals", "skip_empty"})
        keep = _bool(index, params, "keep_originals", False)
        _bool(index, params, "skip_empty", True)
        separator = params.get("separator", " ")
        if len(names) < 2 or not isinstance(separator, str) or len(separator) > 20:
            raise _bad(index, "needs at least two columns and a short separator.")
        taken = set(columns) if keep else set(columns) - set(names)
        _new_names(index, [params["new_name"]], taken)
        first = min(columns.index(name) for name in names)
        if keep:
            return columns[:first] + [params["new_name"]] + columns[first:]
        remaining = [column for column in columns if column not in names]
        before = sum(1 for column in columns[:first] if column not in names)
        return remaining[:before] + [params["new_name"]] + remaining[before:]
    if action == "calculate":
        _check_keys(index, params, {"new_name", "left", "op"}, {"right_column", "right_value", "decimals"})
        if names or params["left"] not in columns or params["op"] not in _ARITHMETIC:
            raise _bad(index, "needs a left column and a supported operation.")
        if ("right_column" in params) == ("right_value" in params):
            raise _bad(index, "needs either a second column or a number.")
        if "right_column" in params and params["right_column"] not in columns:
            raise _bad(index, "references a missing column.")
        if "right_value" in params:
            value = _number(params["right_value"], f"Step {index} number")
            if params["op"] == "divide" and value == 0:
                raise _bad(index, "cannot divide by zero.")
        decimals = params.get("decimals")
        if decimals is not None and (type(decimals) is not int or not 0 <= decimals <= 10):
            raise _bad(index, "decimals must be a whole number from 0 to 10.")
        _new_names(index, [params["new_name"]], set(columns))
        if len(columns) >= MAX_COLUMNS:
            raise _bad(index, "would create too many columns.")
        return columns + [params["new_name"]]
    if action == "group_summarize":
        _check_keys(index, params, {"aggregations"})
        if not names:
            raise _bad(index, "needs at least one grouping column.")
        specs = _aggregation_specs(index, params["aggregations"], set(names))
        if any(spec["column"] is not None and spec["column"] not in columns for spec in specs):
            raise _bad(index, "references a missing column.")
        new = [spec["new_name"] for spec in specs]
        _new_names(index, new, set(names))
        return list(names) + new
    if action == "pivot":
        _check_keys(index, params, {"pivot_column", "function"}, {"value_column"})
        if not names or params["pivot_column"] not in columns or params["pivot_column"] in names:
            raise _bad(index, "needs index columns and a different pivot column.")
        function, value_column = params["function"], params.get("value_column")
        if function not in _FUNCTIONS:
            raise _bad(index, "uses an unsupported summary.")
        if function == "count":
            if value_column is not None and value_column not in columns:
                raise _bad(index, "references a missing column.")
        elif value_column is None or value_column not in columns or value_column in names or value_column == params["pivot_column"]:
            raise _bad(index, "needs a separate value column.")
        return list(names)  # pivot value columns are data dependent
    raise _bad(index, f"uses an unsupported action {action!r}.")


def _text(cell: Any) -> str:
    return text_value(cell)


def _decimal_cell(cell: Any, column: str):
    text = _text(cell).strip()
    if not text:
        return None
    if len(text) > 60:
        raise WorkflowValidationError(f"Column {column!r} contains a value that is not a usable number.")
    try:
        number = Decimal(text)
    except InvalidOperation as error:
        raise WorkflowValidationError(f"Column {column!r} contains a value that is not a number.") from error
    if not number.is_finite() or abs(number) > Decimal("1e30"):
        raise WorkflowValidationError(f"Column {column!r} contains a number that is too large.")
    return number


def _format(number: Decimal, decimals: int | None = None) -> str:
    with localcontext() as context:
        context.prec = 60
        if decimals is not None:
            number = number.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
        text = format(number if decimals is not None else number.normalize(), "f")
    return "0" if text in {"-0", ""} else text


def _matches(op: str, cell: Any, params: dict) -> bool:
    text = _text(cell)
    if op in _EMPTY_OPS:
        return (text.strip() == "") == (op == "is_empty")
    if op in _NUMBER_OPS:
        stripped = text.strip()
        if not stripped or len(stripped) > 60:
            return False
        try:
            number = Decimal(stripped)
        except InvalidOperation:
            return False
        if not number.is_finite():
            return False
        limit = Decimal(str(params["value"]).strip())
        return {"greater_than": number > limit, "less_than": number < limit,
                "at_least": number >= limit, "at_most": number <= limit}[op]
    fold = (lambda value: value.casefold()) if params.get("ignore_case") else (lambda value: value)
    text = fold(text)
    if op == "in_list":
        return text in {fold(item) for item in params["values"]}
    value = fold(params["value"])
    return {"equals": text == value, "not_equals": text != value, "contains": value in text,
            "not_contains": value not in text, "starts_with": text.startswith(value),
            "ends_with": text.endswith(value)}[op]


def _aggregate(function: str, numbers: list[Decimal], count: int, decimals_for_average=10) -> str:
    if function == "count":
        return str(count)
    if not numbers:
        return "0" if function == "sum" else ""
    with localcontext() as context:
        context.prec = 60
        if function == "sum":
            return _format(sum(numbers, Decimal(0)))
        if function == "average":
            return _format(sum(numbers, Decimal(0)) / len(numbers), decimals_for_average).rstrip("0").rstrip(".") or "0"
        return _format(min(numbers) if function == "min" else max(numbers))


def apply(action: str, names: list[str], params: dict, columns: list[str], rows: list[list[Any]]):
    """Return (columns, rows, changed) for one validated step."""
    if action in workflow_source_actions.ACTIONS:
        return workflow_source_actions.apply(action, names, params, columns, rows)
    if action == "filter_rows":
        index = columns.index(names[0])
        keep_matches = params.get("mode", "keep") == "keep"
        kept = [row for row in rows if _matches(params["op"], row[index], params) == keep_matches]
        return list(columns), kept, len(rows) - len(kept)
    if action == "replace":
        index = columns.index(names[0])
        changed = 0
        for row in rows:
            old = row[index]
            if old is None:
                continue
            if not isinstance(old, str):
                raise WorkflowValidationError(f"Replacement requires text or empty cells in column {columns[index]!r}.")
            new = old.replace(params["old"], params["new"], 1)
            if new != old:
                row[index] = new
                changed += 1
        return list(columns), rows, changed
    if action == "replace_values":
        indices = [columns.index(name) for name in names]
        find, replace = params["find"], params["replace"]
        match, ignore = params.get("match", "exact"), params.get("ignore_case", False)
        pattern = re.compile(re.escape(find), re.IGNORECASE if ignore else 0)
        changed = 0
        for row in rows:
            for index in indices:
                old = row[index]
                if old is None:
                    old_text = ""
                elif isinstance(old, str):
                    old_text = old
                else:
                    raise WorkflowValidationError(f"Replacement requires text or empty cells in column {columns[index]!r}.")
                if match == "exact":
                    same = old_text.casefold() == find.casefold() if ignore else old_text == find
                    new = replace if same else old_text
                else:
                    new = pattern.sub(lambda _match: replace, old_text)
                if new != old_text:
                    row[index] = new
                    changed += 1
        return list(columns), rows, changed
    if action == "split_column":
        index = columns.index(names[0])
        keep = params.get("keep_original", False)
        count = len(params["new_names"])
        result_rows = []
        for row in rows:
            parts = _text(row[index]).split(params["delimiter"], count - 1)
            parts += [""] * (count - len(parts))
            result_rows.append(row[:index + 1] + parts + row[index + 1:] if keep else row[:index] + parts + row[index + 1:])
        return validate(action, 0, names, params, columns), result_rows, len(rows)
    if action == "merge_columns":
        indices = [columns.index(name) for name in names]
        first = min(indices)
        keep = params.get("keep_originals", False)
        skip = params.get("skip_empty", True)
        separator = params.get("separator", " ")
        result_rows = []
        for row in rows:
            values = [_text(row[i]) for i in sorted(indices)]
            merged = separator.join(value for value in values if value or not skip)
            if keep:
                result_rows.append(row[:first] + [merged] + row[first:])
            else:
                kept = [value for i, value in enumerate(row) if i not in indices]
                before = sum(1 for i in range(first) if i not in indices)
                result_rows.append(kept[:before] + [merged] + kept[before:])
        return validate(action, 0, names, params, columns), result_rows, len(rows)
    if action == "calculate":
        left_index = columns.index(params["left"])
        right_index = columns.index(params["right_column"]) if "right_column" in params else None
        constant = _number(params["right_value"], "number") if "right_value" in params else None
        decimals = params.get("decimals")
        result_rows = []
        blanks = 0
        for row in rows:
            left = _decimal_cell(row[left_index], params["left"])
            right = constant if right_index is None else _decimal_cell(row[right_index], params["right_column"])
            value = ""
            if left is not None and right is not None:
                try:
                    with localcontext() as context:
                        context.prec, context.Emax, context.Emin = 60, 200, -200
                        op = params["op"]
                        if op == "divide" and right == 0:
                            raise ZeroDivisionError
                        result = {"add": lambda: left + right, "subtract": lambda: left - right,
                                  "multiply": lambda: left * right, "divide": lambda: left / right}[op]()
                        if abs(result) > Decimal("1e30"):
                            raise ArithmeticError
                        value = _format(result, decimals)
                except ZeroDivisionError:
                    value = ""
                except ArithmeticError as error:
                    raise WorkflowValidationError("A calculation produced a number that is too large.") from error
            if value == "":
                blanks += 1
            result_rows.append(row + [value])
        return columns + [params["new_name"]], result_rows, len(rows) - blanks
    if action in {"group_summarize", "pivot"}:
        return _reshape(action, names, params, columns, rows)
    raise WorkflowValidationError(f"Unsupported action {action!r}.")


def _reshape(action, names, params, columns, rows):
    key_indices = [columns.index(name) for name in names]
    groups: dict[tuple, list[list[Any]]] = {}
    for row in rows:
        groups.setdefault(tuple(_text(row[i]) for i in key_indices), []).append(row)
    if action == "group_summarize":
        specs = params["aggregations"]
        out = []
        for key, members in groups.items():
            result = list(key)
            for spec in specs:
                numbers = []
                if spec.get("column") is not None:
                    column_index = columns.index(spec["column"])
                    numbers = [n for n in (_decimal_cell(m[column_index], spec["column"]) for m in members) if n is not None]
                result.append(_aggregate(spec["function"], numbers, len(members)))
            out.append(result)
        return list(names) + [spec["new_name"] for spec in specs], out, len(rows) - len(out)
    pivot_index = columns.index(params["pivot_column"])
    function = params["function"]
    value_column = params.get("value_column")
    value_index = columns.index(value_column) if value_column is not None else None
    labels: list[str] = []
    for row in rows:
        label = _text(row[pivot_index]) or "(blank)"
        if label not in labels:
            labels.append(label)
            if len(labels) > MAX_PIVOT_VALUES:
                raise WorkflowValidationError(f"The pivot column has more than {MAX_PIVOT_VALUES} distinct values.")
    new_columns = list(names) + labels
    if len(set(new_columns)) != len(new_columns) or len(new_columns) > MAX_COLUMNS:
        raise WorkflowValidationError("The pivot would create duplicate or too many columns.")
    out = []
    for key, members in groups.items():
        cells = []
        for label in labels:
            part = [m for m in members if (_text(m[pivot_index]) or "(blank)") == label]
            numbers = [] if value_index is None else [
                n for n in (_decimal_cell(m[value_index], value_column) for m in part) if n is not None]
            cells.append(_aggregate(function, numbers, len(part)) if part else ("0" if function == "count" else ""))
        out.append(list(key) + cells)
    return new_columns, out, len(rows) - len(out)
