"""Strict, bounded implementations of Source actions for reusable workflows."""

import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation, localcontext

import numpy as np
import polars as pl

from .strict_workflow import WorkflowFormula, WorkflowValidationError, text_value

ACTIONS = {"regex_replace", "impute", "cast", "map", "conditional"}
_MAX_OUTPUT = 20 * 1024 * 1024
_DATE_FORMATS = {"%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"}
_FLAGS = {"i": "i", "ignorecase": "i", "ignore_case": "i", "ic": "i",
          "m": "m", "multiline": "m", "s": "s", "dotall": "s", "x": "x", "verbose": "x"}


def _fail(index, message):
    raise WorkflowValidationError(f"Step {index} {message}")


def _keys(index, obj, required, optional=()):
    if not isinstance(obj, dict) or set(obj) - set(required) - set(optional) or set(required) - set(obj):
        _fail(index, "has unsupported or missing settings.")


def _scalar(value):
    return isinstance(value, (str, int, float, bool)) and (
        not isinstance(value, float) or math.isfinite(value)
    ) and len(str(value)) <= 10_000


def source_conditional(step, columns, index):
    params = step.get("params")
    if step.get("action") != "conditional" or step.get("column") is not None or not isinstance(params, dict):
        return step
    _keys(index, params, {"condition", "action_text"})
    text = params["action_text"]
    if not isinstance(text, str) or len(text) > 10_000:
        _fail(index, "needs a supported conditional assignment.")
    match = re.fullmatch(r"\s*set\s+(.+?)\s+to\s+(.+?)\s*", text, flags=re.IGNORECASE)
    if not match or match.group(1).strip() not in columns:
        _fail(index, "supports only conditional 'set column to value' assignments; review other actions separately.")
    value = match.group(2).strip()
    if value.startswith(("'", '"')):
        if len(value) < 2 or value[-1] != value[0] or value[0] in value[1:-1]:
            _fail(index, "has an ambiguous conditional assignment value.")
        value = value[1:-1]
    elif not re.fullmatch(r"[\w .+-]+", value):
        _fail(index, "has an ambiguous conditional assignment value.")
    return {"action": "conditional", "column": match.group(1).strip(),
            "params": {"condition": params["condition"], "value": value}}


def _regex(index, pattern, replacement, flags=None):
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= 512:
        _fail(index, "needs a regular expression of at most 512 characters.")
    if not isinstance(replacement, str) or len(replacement) > 1000:
        _fail(index, "needs replacement text of at most 1000 characters.")
    tokens = [] if flags is None or flags == "" else flags.split(",") if isinstance(flags, str) else flags
    if not isinstance(tokens, list) or any(not isinstance(token, str) or token.strip().lower() not in _FLAGS for token in tokens):
        _fail(index, "has unsupported regular expression flags.")
    prefix = "".join(sorted({_FLAGS[token.strip().lower()] for token in tokens}))
    try:
        py_pattern = re.compile(pattern)
        rust_pattern = f"(?{prefix}){pattern}" if prefix else pattern
        pl.Series("value", [""]).str.contains(rust_pattern)
    except (re.error, RecursionError, OverflowError, pl.exceptions.PolarsError) as error:
        raise WorkflowValidationError(f"Step {index} has an invalid or unsupported regular expression.") from error
    result = []
    references = 0
    position = 0
    while position < len(replacement):
        char = replacement[position]
        if char != "\\":
            result.append("$$" if char == "$" else char)
            position += 1
            continue
        position += 1
        if position == len(replacement):
            _fail(index, "has an invalid replacement escape.")
        char = replacement[position]
        if char.isascii() and char.isdigit() and char != "0":
            end = position + 1
            while end < len(replacement) and end - position < 2 and replacement[end].isascii() and replacement[end].isdigit():
                end += 1
            group = int(replacement[position:end])
            if group > py_pattern.groups:
                _fail(index, "references a missing regular expression group.")
            result.append(f"${{{group}}}")
            references += 1
            position = end
        elif char in {"\\", "n", "r", "t"}:
            result.append({"\\": "\\", "n": "\n", "r": "\r", "t": "\t"}[char])
            position += 1
        else:
            _fail(index, "has an unsupported replacement escape.")
    return rust_pattern, "".join(result), references


def _condition(index, condition, columns, depth=0, count=None):
    if count is None:
        count = [0]
    count[0] += 1
    if count[0] > 100:
        _fail(index, "has too many conditions.")
    if depth > 8 or not isinstance(condition, dict):
        _fail(index, "has an invalid or excessively nested condition.")
    op = condition.get("op")
    if not isinstance(op, str):
        _fail(index, "has an invalid condition operator.")
    if op in {"and", "or"}:
        _keys(index, condition, {"op", "conds"})
        children = condition["conds"]
        if not isinstance(children, list) or not 1 <= len(children) <= 20:
            _fail(index, "needs 1 to 20 conditions.")
        return 1 + sum(_condition(index, child, columns, depth + 1, count) for child in children)
    if op == "not":
        _keys(index, condition, {"op", "cond"})
        return 1 + _condition(index, condition["cond"], columns, depth + 1, count)
    _keys(index, condition, {"column", "op", "value"})
    value = condition["value"]
    if not isinstance(condition["column"], str) or condition["column"] not in columns or op not in {"=", "==", "!=", "<>", ">", "<", ">=", "<=", "in", "contains"}:
        _fail(index, "has an unsupported condition or missing column.")
    if op == "in":
        if not isinstance(value, list) or not 1 <= len(value) <= 100 or not all(_scalar(v) for v in value):
            _fail(index, "needs a bounded list of condition values.")
    elif not _scalar(value):
        _fail(index, "needs a valid condition value.")
    if op in {">", "<", ">=", "<="}:
        _decimal(value, f"Step {index} condition")
    if op == "contains":
        _regex(index, str(value), "")
    return 1


def validate(action, index, names, params, columns):
    if len(names) != 1:
        _fail(index, "needs exactly one target column.")
    if action == "regex_replace":
        _keys(index, params, {"pattern", "replace"}, {"flags"})
        _regex(index, params["pattern"], params["replace"], params.get("flags"))
    elif action == "map":
        _keys(index, params, {"mapping"})
        mapping = params["mapping"]
        if (not isinstance(mapping, dict) or not 1 <= len(mapping) <= 1000
                or any(not isinstance(k, str) or len(k) > 1000 or not _scalar(v) for k, v in mapping.items())):
            _fail(index, "needs 1 to 1000 valid text mappings.")
    elif action == "cast":
        _keys(index, params, {"to"}, {"fmt", "errors"})
        target = params["to"]
        if not isinstance(target, str) or target not in {"int", "integer", "float", "double", "str", "string", "datetime", "date", "ts", "bool", "boolean", "category", "cat"}:
            _fail(index, "uses an unsupported cast type.")
        if "errors" in params and params["errors"] != "raise":
            _fail(index, "must stop on invalid cast values; coercion and ignore are not supported.")
        if "fmt" in params and (target not in {"datetime", "date", "ts"} or not isinstance(params["fmt"], str) or params["fmt"] not in _DATE_FORMATS):
            _fail(index, "uses an unsupported date format.")
    elif action == "conditional":
        _keys(index, params, {"value", "condition"})
        if not _scalar(params["value"]):
            _fail(index, "needs a valid conditional value.")
        if _condition(index, params["condition"], columns) > 100:
            _fail(index, "has too many conditions.")
    elif action == "impute":
        _keys(index, params, {"strategy"}, {"value", "source", "sources", "source_columns", "group_by", "treat_as_missing", "model"})
        strategy = params["strategy"]
        if not isinstance(strategy, str) or strategy not in {"constant", "empty_string", "mean", "average", "median", "mode", "most_common",
                            "ffill", "forward_fill", "bfill", "backfill", "from_column", "row_mean", "regression"}:
            _fail(index, "uses an unsupported imputation strategy.")
        if "value" in params and (strategy != "constant" or not _scalar(params["value"])):
            _fail(index, "has an invalid imputation value.")
        if strategy == "constant" and "value" not in params:
            _fail(index, "needs a constant value.")
        if "sources" in params and "source_columns" in params:
            _fail(index, "must specify source columns only once.")
        sources = params.get("sources", params.get("source_columns"))
        if sources is not None and (strategy not in {"row_mean", "regression"} or not isinstance(sources, list)
                                    or not 1 <= len(sources) <= 20
                                    or any(not isinstance(c, str) or c not in columns for c in sources)
                                    or len(set(sources)) != len(sources)):
            _fail(index, "needs 1 to 20 distinct existing source columns.")
        if strategy in {"row_mean", "regression"} and not sources:
            _fail(index, "needs source columns.")
        source = params.get("source")
        if source is not None and (strategy not in {"from_column", "mean", "average", "median", "mode", "most_common"}
                                   or not isinstance(source, str) or source not in columns):
            _fail(index, "references an invalid source column.")
        if strategy == "from_column" and not source:
            _fail(index, "needs a source column.")
        group = params.get("group_by")
        if group is not None and (strategy not in {"mean", "average", "median", "mode", "most_common", "regression"}
                                  or not isinstance(group, str) or group not in columns):
            _fail(index, "references an invalid grouping column.")
        if "model" in params and (strategy != "regression" or not isinstance(params["model"], str) or params["model"] not in {"linear", "ols"}):
            _fail(index, "supports only linear regression; other models are not supported.")
        sentinels = params.get("treat_as_missing", [])
        if not isinstance(sentinels, list) or len(sentinels) > 100 or not all(_scalar(v) for v in sentinels):
            _fail(index, "needs a bounded list of missing-value markers.")
    return list(columns)


def _decimal(value, label):
    text = str(value).strip()
    if len(text) > 60:
        raise WorkflowValidationError(f"{label} is not a bounded finite number.")
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError) as error:
        raise WorkflowValidationError(f"{label} is not a valid number.") from error
    if not number.is_finite() or abs(number.as_tuple().exponent) > 60 or number.copy_abs() > Decimal("1e30"):
        raise WorkflowValidationError(f"{label} is not a bounded finite number.")
    return number


def _number_text(value):
    if not value.is_finite() or abs(value.as_tuple().exponent) > 120 or value.copy_abs() > Decimal("1e30"):
        raise WorkflowValidationError("Transformation result is not a bounded finite number.")
    if value == 0:
        return "0"
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _regex_column(values, pattern, replacement, references, max_output):
    try:
        series = pl.Series("value", values, dtype=pl.String)
        counts = series.str.count_matches(pattern).to_list()
        limit = 0
        for value, count in zip(values, counts):
            if value is not None:
                size = len(value.encode("utf-8"))
                limit += size + count * (len(replacement.encode("utf-8")) + references * size)
                if limit > max_output:
                    raise WorkflowValidationError("Regular expression output may exceed the supported size.")
        return series.str.replace_all(pattern, replacement).to_list()
    except pl.exceptions.PolarsError as error:
        raise WorkflowValidationError("The regular expression could not be applied safely.") from error


def _mask(condition, columns, rows):
    op = condition["op"]
    if op in {"and", "or"}:
        masks = [_mask(child, columns, rows) for child in condition["conds"]]
        return [all(items) if op == "and" else any(items) for items in zip(*masks)]
    if op == "not":
        return [not value for value in _mask(condition["cond"], columns, rows)]
    index = columns.index(condition["column"])
    values = [text_value(row[index]) for row in rows]
    target = condition["value"]
    if op == "contains":
        pattern, _, _ = _regex(1, str(target), "")
        try:
            return pl.Series("value", values, dtype=pl.String).str.contains(pattern).to_list()
        except pl.exceptions.PolarsError as error:
            raise WorkflowValidationError("The condition pattern could not be applied safely.") from error
    if op == "in":
        choices = {text_value(item) for item in target}
        return [value in choices for value in values]
    if op in {">", "<", ">=", "<="}:
        right = _decimal(target, "Condition value")
        result = []
        for row_number, value in enumerate(values, 2):
            if not value.strip():
                result.append(False)
                continue
            left = _decimal(value, f"Condition value at row {row_number}")
            result.append({">": left > right, "<": left < right, ">=": left >= right, "<=": left <= right}[op])
        return result
    right = text_value(target)
    return [value == right if op in {"=", "=="} else value != right for value in values]


def _cast(value, params, row_number):
    target = params["to"]
    if not value.strip():
        return value
    if target in {"str", "string", "category", "cat"}:
        return value
    if target in {"int", "integer", "float", "double"}:
        number = _decimal(value, f"Cast value at row {row_number}")
        if target in {"int", "integer"} and number != number.to_integral_value():
            raise WorkflowValidationError(f"Cast value at row {row_number} is not an integer.")
        return _number_text(number)
    if target in {"bool", "boolean"}:
        value = value.strip().lower()
        if value in {"true", "t", "yes", "y", "1"}:
            return "true"
        if value in {"false", "f", "no", "n", "0"}:
            return "false"
        raise WorkflowValidationError(f"Cast value at row {row_number} is not a supported boolean.")
    try:
        date = datetime.strptime(value.strip(), params["fmt"]) if params.get("fmt") else datetime.fromisoformat(value.strip())
        if params.get("fmt") and date.strftime(params["fmt"]) != value.strip():
            raise ValueError("Date does not match the specified format")
    except ValueError as error:
        raise WorkflowValidationError(f"Cast value at row {row_number} is not a valid date or time.") from error
    if target == "date":
        if date.time().isoformat() != "00:00:00" or date.tzinfo is not None:
            raise WorkflowValidationError(f"Cast value at row {row_number} contains a time or timezone.")
        return date.date().isoformat()
    return date.date().isoformat() if date.time().isoformat() == "00:00:00" and date.tzinfo is None else date.isoformat(sep=" ")


def _impute(names, params, columns, rows, other_bytes):
    target = columns.index(names[0])
    sentinels = {text_value(value) for value in params.get("treat_as_missing", [])}
    missing = lambda value: value is None or value == "" or text_value(value) in sentinels
    strategy = params["strategy"]
    group_index = columns.index(params["group_by"]) if params.get("group_by") else None
    groups = defaultdict(list)
    for row_index, row in enumerate(rows):
        groups[text_value(row[group_index]) if group_index is not None else ""].append(row_index)
    if strategy == "regression":
        sources = params.get("sources", params.get("source_columns"))
        if len(groups) > 256 or len(rows) * len(sources) > 1_000_000:
            raise WorkflowValidationError("Regression imputation exceeds the supported group or predictor workload.")
    changed = 0
    total_bytes = other_bytes + sum(len(text_value(row[target]).encode("utf-8")) for row in rows)
    for indices in groups.values():
        needed = [i for i in indices if missing(rows[i][target])]
        if not needed:
            continue
        fills = {}
        if strategy in {"constant", "empty_string"}:
            fills = {i: text_value(params.get("value", "")) for i in needed}
        elif strategy == "from_column":
            source = columns.index(params["source"])
            fills = {i: text_value(rows[i][source]) for i in needed}
        elif strategy in {"ffill", "forward_fill", "bfill", "backfill"}:
            last = None
            for i in (reversed(indices) if strategy in {"bfill", "backfill"} else indices):
                if missing(rows[i][target]):
                    if last is not None:
                        fills[i] = last
                else:
                    last = text_value(rows[i][target])
        elif strategy in {"mean", "average", "median", "mode", "most_common"}:
            source = columns.index(params.get("source", names[0]))
            values = [text_value(rows[i][source]) for i in indices if not missing(rows[i][source])]
            if not values:
                raise WorkflowValidationError("Imputation has no usable values for a group.")
            if strategy in {"mode", "most_common"}:
                counts = Counter(values)
                largest = max(counts.values())
                result = min(value for value, count in counts.items() if count == largest)
            else:
                numbers = sorted(_decimal(value, "Imputation source value") for value in values)
                with localcontext() as context:
                    context.prec = 60
                    middle = len(numbers) // 2
                    result = _number_text(sum(numbers, Decimal(0)) / len(numbers) if strategy in {"mean", "average"}
                                          else numbers[middle] if len(numbers) % 2 else (numbers[middle - 1] + numbers[middle]) / 2)
            fills = {i: result for i in needed}
        elif strategy == "row_mean":
            sources = [columns.index(name) for name in params.get("sources", params.get("source_columns"))]
            for i in needed:
                values = [_decimal(rows[i][col], f"Imputation value at row {i + 2}") for col in sources if not missing(rows[i][col])]
                if not values:
                    raise WorkflowValidationError(f"Imputation has no usable source values at row {i + 2}.")
                with localcontext() as context:
                    context.prec = 60
                    fills[i] = _number_text(sum(values, Decimal(0)) / len(values))
        elif strategy == "regression":
            sources = [columns.index(name) for name in params.get("sources", params.get("source_columns"))]
            train = [i for i in indices if not missing(rows[i][target]) and all(not missing(rows[i][col]) for col in sources)]
            if len(train) < len(sources) + 1 or len(train) > 100_000:
                raise WorkflowValidationError("Regression imputation needs enough complete training rows.")
            x = np.array([[1.0] + [float(_decimal(rows[i][col], f"Regression value at row {i + 2}")) for col in sources] for i in train])
            y = np.array([float(_decimal(rows[i][target], f"Regression value at row {i + 2}")) for i in train])
            try:
                coefficients, _, rank, singular = np.linalg.lstsq(x, y, rcond=None)
            except np.linalg.LinAlgError as error:
                raise WorkflowValidationError("Regression imputation could not fit the data.") from error
            if (rank != len(sources) + 1 or not np.isfinite(coefficients).all()
                    or singular[-1] <= singular[0] * 1e-12):
                raise WorkflowValidationError("Regression imputation requires independent, finite training data.")
            for i in needed:
                if any(missing(rows[i][col]) for col in sources):
                    raise WorkflowValidationError(f"Regression imputation has a missing predictor at row {i + 2}.")
                prediction = float(np.dot([1.0] + [float(_decimal(rows[i][col], f"Regression value at row {i + 2}")) for col in sources], coefficients))
                if not math.isfinite(prediction) or abs(prediction) > 1e30:
                    raise WorkflowValidationError(f"Regression prediction at row {i + 2} is out of range.")
                fills[i] = _number_text(Decimal(str(prediction)))
        for i, value in fills.items():
            if rows[i][target] != value:
                total_bytes += len(value.encode("utf-8")) - len(text_value(rows[i][target]).encode("utf-8"))
                if total_bytes > _MAX_OUTPUT:
                    raise WorkflowValidationError("Imputation output exceeds the supported size.")
                rows[i][target] = value
                changed += 1
    return changed


def apply(action, names, params, columns, rows):
    target = columns.index(names[0])
    old_values = [row[target] for row in rows]
    other_bytes = sum(len((value.expression if isinstance(value, WorkflowFormula) else text_value(value)).encode("utf-8"))
                      for row in rows for index, value in enumerate(row) if index != target)
    if other_bytes > _MAX_OUTPUT:
        raise WorkflowValidationError("Transformation output exceeds the supported size.")
    if action == "regex_replace":
        pattern, replacement, references = _regex(1, params["pattern"], params["replace"], params.get("flags"))
        values = _regex_column([None if value is None else text_value(value) for value in old_values],
                               pattern, replacement, references, _MAX_OUTPUT - other_bytes)
    elif action == "map":
        mapping = {key: text_value(value) for key, value in params["mapping"].items()}
        values = (mapping.get(text_value(value), value) if value is not None else None for value in old_values)
    elif action == "cast":
        values = (None if value is None else _cast(text_value(value), params, i + 2) for i, value in enumerate(old_values))
    elif action == "conditional":
        mask = _mask(params["condition"], columns, rows)
        values = (text_value(params["value"]) if match else value for match, value in zip(mask, old_values))
    else:
        changed = _impute(names, params, columns, rows, other_bytes)
        if other_bytes + sum(len(text_value(row[target]).encode("utf-8")) for row in rows) > _MAX_OUTPUT:
            raise WorkflowValidationError("Imputation output exceeds the supported size.")
        return list(columns), rows, changed
    total_bytes = other_bytes
    changed = 0
    for row, old, value in zip(rows, old_values, values):
        total_bytes += len(text_value(value).encode("utf-8"))
        if total_bytes > _MAX_OUTPUT:
            raise WorkflowValidationError("Transformation output exceeds the supported size.")
        if old != value:
            row[target] = value
            changed += 1
    return list(columns), rows, changed


def _excel_number(value, *, integer=False):
    number = _decimal(value, "Workbook value")
    digits = list(number.as_tuple().digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
    if len(digits) > 15:
        raise WorkflowValidationError("Workbook numbers must fit Excel's 15-digit precision.")
    if integer:
        if number != number.to_integral_value():
            raise WorkflowValidationError("Workbook value is not an integer.")
        if int(float(number)) != int(number):
            raise WorkflowValidationError("Workbook integer cannot be represented safely.")
        return int(number)
    result = float(number)
    if not math.isfinite(result) or Decimal(str(result)) != number:
        raise WorkflowValidationError("Workbook number cannot be represented safely.")
    return result


def _excel_scalar(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _excel_number(value, integer=True)
    if isinstance(value, float):
        return _excel_number(value)
    return value


def _excel_statistic(value):
    number = Decimal(value)
    if not number.is_finite() or number.copy_abs() > Decimal("1e30") or abs(number.as_tuple().exponent) > 120:
        raise WorkflowValidationError("Workbook statistic is outside the supported numeric range.")
    with localcontext() as context:
        context.prec = 15
        rounded = +number
    return _excel_number(rounded)


def _condition_columns(condition):
    if condition["op"] in {"and", "or"}:
        return {name for child in condition["conds"] for name in _condition_columns(child)}
    if condition["op"] == "not":
        return _condition_columns(condition["cond"])
    return {condition["column"]}


def apply_workbook(action, names, params, columns, rows):
    target = columns.index(names[0])
    referenced = {names[0]}
    if action == "conditional":
        referenced.update(_condition_columns(params["condition"]))
    if action == "impute":
        referenced.update(params.get("sources", params.get("source_columns", [])))
        referenced.update(params[key] for key in ("source", "group_by") if params.get(key) is not None)
    indices = [columns.index(name) for name in referenced]
    if any(isinstance(row[index], WorkflowFormula) for row in rows for index in indices):
        raise WorkflowValidationError("Workbook formula cells cannot be used by this transformation.")
    before = [row[target] for row in rows]
    mask = _mask(params["condition"], columns, rows) if action == "conditional" else []
    source_values = [list(row) for row in rows] if action == "impute" else []
    columns, rows, _ = apply(action, names, params, columns, rows)
    strategy = params.get("strategy")
    sentinels = {text_value(value) for value in params.get("treat_as_missing", [])}

    def missing(value):
        return value is None or value == "" or text_value(value) in sentinels

    donors = [None] * len(before)
    if action == "impute" and strategy in {"ffill", "forward_fill", "bfill", "backfill"}:
        forward = strategy in {"ffill", "forward_fill"}
        last = None
        for index in (range(len(before)) if forward else range(len(before) - 1, -1, -1)):
            if missing(before[index]):
                donors[index] = last
            else:
                last = before[index]
    modes = {}
    if action == "impute" and strategy in {"mode", "most_common"}:
        source = columns.index(params.get("source", names[0]))
        group = columns.index(params["group_by"]) if params.get("group_by") else None
        for original in source_values:
            candidate = original[source]
            if missing(candidate):
                continue
            key = (text_value(original[group]) if group is not None else "", text_value(candidate))
            if key not in modes:
                modes[key] = candidate
            elif type(modes[key]) is not type(candidate) or modes[key] != candidate:
                modes[key] = text_value(candidate)
    changed = 0
    for index, (row, old) in enumerate(zip(rows, before)):
        value = row[target]
        if action == "cast" and old is not None and text_value(old).strip():
            kind = params["to"]
            if kind in {"int", "integer", "float", "double"}:
                value = _excel_number(value, integer=kind in {"int", "integer"})
            elif kind in {"bool", "boolean"}:
                value = value == "true"
            elif kind in {"date", "datetime", "ts"}:
                parsed = datetime.fromisoformat(value)
                if parsed.tzinfo is not None:
                    raise WorkflowValidationError("Excel date cells cannot contain a timezone.")
                value = parsed.date() if kind == "date" else parsed
        elif action == "map" and old is not None and text_value(old) in params["mapping"]:
            value = _excel_scalar(params["mapping"][text_value(old)])
        elif action == "conditional" and mask[index]:
            value = _excel_scalar(params["value"])
        elif action == "impute" and missing(old) and text_value(value) != text_value(old):
            if strategy in {"mean", "average", "median", "row_mean", "regression"}:
                value = _excel_statistic(value)
            elif strategy == "constant":
                value = _excel_scalar(params["value"])
            elif strategy == "from_column":
                value = source_values[index][columns.index(params["source"])]
            elif strategy in {"ffill", "forward_fill", "bfill", "backfill"}:
                value = donors[index]
            elif strategy in {"mode", "most_common"}:
                group = columns.index(params["group_by"]) if params.get("group_by") else None
                key = (text_value(source_values[index][group]) if group is not None else "", text_value(value))
                value = modes[key]
        elif action != "cast" and text_value(value) == text_value(old):
            value = old
        if old is None and value == "":
            value = None
        if (type(old) is not type(value) or old != value) and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = _excel_scalar(value)
        if value is not None and not isinstance(value, (str, bool, int, float, date, datetime, time)):
            raise WorkflowValidationError("Workbook transformation produced an unsupported cell type.")
        row[target] = value
        if type(old) is not type(value) or old != value:
            changed += 1
    return columns, rows, changed
