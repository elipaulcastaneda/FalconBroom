"""Data-quality rules, input column matching and run comparison for reusable workflows.

Everything here is local, deterministic and side-effect free. Findings report counts
and row numbers only; they never copy cell values into history or messages.
"""

import difflib
import math
import re
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from .strict_workflow import WorkflowFormula, WorkflowValidationError, WorkflowTable, text_value

MAX_RULES = 50
MAX_ALLOWED_VALUES = 100
MAX_SAMPLE_ROWS = 5
_SEVERITIES = {"block", "warn"}
_RULE_FIELDS = {
    "min_rows": {"type", "severity", "value"},
    "max_rows": {"type", "severity", "value"},
    "not_empty": {"type", "severity", "column"},
    "unique": {"type", "severity", "column"},
    "allowed_values": {"type", "severity", "column", "values"},
    "number_range": {"type", "severity", "column", "min", "max"},
    "date_range": {"type", "severity", "column", "format", "min", "max"},
    "column_compare": {"type", "severity", "column", "other_column", "operator", "tolerance"},
    "total_matches": {"type", "severity", "column", "other_column", "expected", "tolerance"},
}
_DATE_FORMATS = {"YYYY-MM-DD": "%Y-%m-%d", "MM/DD/YYYY": "%m/%d/%Y", "DD/MM/YYYY": "%d/%m/%Y"}
_COLUMN_RULE_OPTIONS = {"max_failure_percent", "formula_policy"}


def _date(value: Any, date_format: str) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    value = value.strip()
    fmt = _DATE_FORMATS[date_format]
    try:
        parsed = datetime.strptime(value, fmt)
    except ValueError:
        return None
    return parsed.date() if parsed.strftime(fmt) == value else None


def _decimal(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise WorkflowValidationError(f"{label} must be a number.")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation as error:
        raise WorkflowValidationError(f"{label} must be a number.") from error
    if not number.is_finite() or abs(number) > Decimal("1e15"):
        raise WorkflowValidationError(f"{label} must be a finite number up to 1e15.")
    return number


def _financial_decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError("Invalid financial number")
    text = str(value).strip()
    if not text or len(text) > 40:
        raise ValueError("Invalid financial number")
    try:
        number = Decimal(text)
    except InvalidOperation as error:
        raise ValueError("Invalid financial number") from error
    if (not number.is_finite() or number.copy_abs() > Decimal("1e15")
            or number.as_tuple().exponent < -6 or len(number.as_tuple().digits) > 22):
        raise ValueError("Financial numbers must have at most six decimal places and magnitude 1e15")
    return number


def validate_rules(rules: Any, columns: list[str]) -> list[dict]:
    """Return normalized rules or raise WorkflowValidationError."""
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise WorkflowValidationError(f"Provide at most {MAX_RULES} data-quality rules.")
    normalized = []
    for index, rule in enumerate(rules, start=1):
        label = f"Rule {index}"
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str) or rule["type"] not in _RULE_FIELDS:
            raise WorkflowValidationError(f"{label} has an unsupported type.")
        kind = rule["type"]
        supported = _RULE_FIELDS[kind] | (_COLUMN_RULE_OPTIONS if kind not in {"min_rows", "max_rows", "column_compare", "total_matches"} else set())
        if set(rule) - supported:
            raise WorkflowValidationError(f"{label} has unsupported settings.")
        severity = rule.get("severity", "block")
        if not isinstance(severity, str) or severity not in _SEVERITIES:
            raise WorkflowValidationError(f"{label} severity must be block or warn.")
        clean: dict[str, Any] = {"type": kind, "severity": severity}
        if kind in {"min_rows", "max_rows"}:
            value = rule.get("value")
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
                raise WorkflowValidationError(f"{label} needs a whole number of rows.")
            clean["value"] = value
        else:
            column = rule.get("column")
            if not isinstance(column, str) or column not in columns:
                raise WorkflowValidationError(f"{label} refers to a column that is not in the workflow output.")
            clean["column"] = column
            if kind in {"column_compare", "total_matches"}:
                other = rule.get("other_column")
                if kind == "column_compare" or other is not None:
                    if not isinstance(other, str) or other not in columns or other == column:
                        raise WorkflowValidationError(f"{label} needs a different existing comparison column.")
                    clean["other_column"] = other
                if kind == "column_compare":
                    if rule.get("operator") not in {"equal", "at_most", "at_least"}:
                        raise WorkflowValidationError(f"{label} needs a supported comparison.")
                    clean["operator"] = rule["operator"]
                else:
                    if (other is None) == ("expected" not in rule):
                        raise WorkflowValidationError(f"{label} needs either an expected total or a comparison column.")
                    if "expected" in rule:
                        try:
                            clean["expected"] = str(_financial_decimal(rule["expected"]))
                        except ValueError as error:
                            raise WorkflowValidationError(f"{label} needs a valid expected total.") from error
                try:
                    tolerance = _financial_decimal(rule.get("tolerance", "0"))
                    if tolerance < 0:
                        raise ValueError("Negative tolerance")
                    clean["tolerance"] = str(tolerance)
                except ValueError as error:
                    raise WorkflowValidationError(f"{label} needs a nonnegative numeric tolerance.") from error
                normalized.append(clean)
                continue
            if "max_failure_percent" in rule:
                threshold = _decimal(rule["max_failure_percent"], f"{label} failure threshold")
                if not 0 <= threshold <= 100:
                    raise WorkflowValidationError(f"{label} failure threshold must be between 0 and 100 percent.")
                clean["max_failure_percent"] = str(threshold)
            if "formula_policy" in rule:
                if not isinstance(rule["formula_policy"], str) or rule["formula_policy"] not in {"skip", "warn", "block"}:
                    raise WorkflowValidationError(f"{label} formula policy must be skip, warn or block.")
                clean["formula_policy"] = rule["formula_policy"]
            if kind == "allowed_values":
                values = rule.get("values")
                if (not isinstance(values, list) or not 1 <= len(values) <= MAX_ALLOWED_VALUES
                        or any(not isinstance(item, str) or len(item) > 200 for item in values)):
                    raise WorkflowValidationError(f"{label} needs 1 to {MAX_ALLOWED_VALUES} allowed text values.")
                clean["values"] = values
            elif kind == "number_range":
                low = rule.get("min")
                high = rule.get("max")
                if low is None and high is None:
                    raise WorkflowValidationError(f"{label} needs a minimum or maximum.")
                if low is not None:
                    clean["min"] = str(_decimal(low, f"{label} minimum"))
                if high is not None:
                    clean["max"] = str(_decimal(high, f"{label} maximum"))
                if "min" in clean and "max" in clean and Decimal(clean["min"]) > Decimal(clean["max"]):
                    raise WorkflowValidationError(f"{label} minimum cannot exceed its maximum.")
            elif kind == "date_range":
                date_format = rule.get("format")
                if not isinstance(date_format, str) or date_format not in _DATE_FORMATS:
                    raise WorkflowValidationError(f"{label} needs a supported date format.")
                clean["format"] = date_format
                for bound in ("min", "max"):
                    if bound in rule:
                        parsed = _date(rule[bound], date_format)
                        if not isinstance(rule[bound], str) or parsed is None:
                            raise WorkflowValidationError(f"{label} {bound} must use the selected date format.")
                        clean[bound] = rule[bound]
                if "min" in clean and "max" in clean and _date(clean["min"], date_format) > _date(clean["max"], date_format):
                    raise WorkflowValidationError(f"{label} minimum cannot exceed its maximum.")
        normalized.append(clean)
    return normalized


def _text(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, str):
        return cell.strip()
    if isinstance(cell, bool):
        return "true" if cell else "false"
    return str(cell)


def _as_decimal(cell: Any) -> Decimal | None:
    if isinstance(cell, bool):
        return None
    if isinstance(cell, float) and not math.isfinite(cell):
        return None
    try:
        number = Decimal(_text(cell))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _finding(index: int, rule: dict, failed: list[int], message: str) -> dict:
    return {
        "rule_index": index, "type": rule["type"], "severity": rule["severity"],
        "column": rule.get("column"), "failed_count": len(failed),
        "sample_rows": failed[:MAX_SAMPLE_ROWS], "message": message,
    }


def evaluate_rules(rules: list[dict], table: WorkflowTable, formula_values: dict[tuple[int, int], Any] | None = None) -> list[dict]:
    """Evaluate validated rules against the final output; return only failed rules."""
    findings = []
    positions = {name: i for i, name in enumerate(table.columns)}
    row_count = len(table.rows)
    for index, rule in enumerate(rules, start=1):
        kind = rule["type"]
        if kind == "min_rows":
            if row_count < rule["value"]:
                findings.append(_finding(index, rule, [], f"Output has {row_count} rows; at least {rule['value']} expected."))
            continue
        if kind == "max_rows":
            if row_count > rule["value"]:
                findings.append(_finding(index, rule, [], f"Output has {row_count} rows; at most {rule['value']} expected."))
            continue
        if kind in {"column_compare", "total_matches"}:
            columns = [rule["column"]] + ([rule["other_column"]] if "other_column" in rule else [])
            if any(name not in positions for name in columns):
                findings.append(_finding(index, rule, [], "A financial comparison column is missing from the output."))
                continue
            invalid, mismatched = [], []
            totals = [Decimal(0) for _ in columns]
            with localcontext() as context:
                context.prec = 50
                for row_number, row in enumerate(table.rows, start=2):
                    try:
                        values = [_financial_decimal(row[positions[name]]) for name in columns]
                    except ValueError:
                        invalid.append(row_number)
                        continue
                    if kind == "total_matches":
                        totals = [total + value for total, value in zip(totals, values)]
                    else:
                        difference = values[0] - values[1]
                        tolerance = Decimal(rule["tolerance"])
                        match = {
                            "equal": abs(difference) <= tolerance,
                            "at_most": difference <= tolerance,
                            "at_least": difference >= -tolerance,
                        }[rule["operator"]]
                        if not match:
                            mismatched.append(row_number)
                if kind == "column_compare" and mismatched and invalid:
                    failed = sorted(invalid + mismatched)
                    findings.append(_finding(
                        index, rule, failed,
                        f"{len(mismatched)} row(s) do not meet the numeric column comparison; "
                        f"{len(invalid)} row(s) have missing, formula or invalid financial values.",
                    ))
                elif invalid:
                    findings.append(_finding(index, rule, invalid,
                                             f"{len(invalid)} row(s) have missing, formula or invalid financial values; comparison was incomplete."))
                elif kind == "total_matches":
                    target = totals[1] if len(totals) == 2 else Decimal(rule["expected"])
                    if abs(totals[0] - target) > Decimal(rule["tolerance"]):
                        findings.append(_finding(index, rule, [], "The financial totals differ by more than the allowed tolerance."))
                elif mismatched:
                    findings.append(_finding(index, rule, mismatched,
                                             f"{len(mismatched)} row(s) do not meet the numeric column comparison."))
            continue
        col = positions.get(rule["column"])
        if col is None:
            findings.append(_finding(index, rule, [], f"Column '{rule['column']}' is missing from the output."))
            continue
        cells = []
        unknown = []
        for r, row in enumerate(table.rows, start=2):
            cell = row[col]
            if isinstance(cell, WorkflowFormula):
                if "formula_policy" not in rule:
                    continue
                if formula_values is None or (r, col + 1) not in formula_values:
                    unknown.append(r)
                    continue
                cell = formula_values[(r, col + 1)]
            cells.append((r, cell))
        if unknown and rule.get("formula_policy") in {"warn", "block"}:
            policy = rule["formula_policy"]
            findings.append(_finding(index, {**rule, "severity": policy}, unknown,
                                     f"{len(unknown)} formula value(s) in '{rule['column']}' could not be calculated."))
        failed: list[int] = []
        if kind == "not_empty":
            eligible = len(cells)
            for r, cell in cells:
                if _text(cell) == "":
                    failed.append(r)
            message = f"{len(failed)} empty value(s) in '{rule['column']}'."
        elif kind == "unique":
            seen: set[str] = set()
            duplicated: set[str] = set()
            keys = []
            for r, cell in cells:
                key = None if _text(cell) == "" else _text(cell)
                keys.append((r, key))
                if key is not None:
                    (duplicated if key in seen else seen).add(key)
            eligible = sum(key is not None for _, key in keys)
            failed = [r for r, key in keys if key in duplicated]
            message = f"{len(failed)} row(s) share a duplicate value in '{rule['column']}'."
        elif kind == "allowed_values":
            allowed = set(rule["values"])
            eligible = 0
            for r, cell in cells:
                if _text(cell) == "":
                    continue
                eligible += 1
                if _text(cell) not in allowed:
                    failed.append(r)
            message = f"{len(failed)} value(s) in '{rule['column']}' are not in the allowed list."
        elif kind == "number_range":
            low = Decimal(rule["min"]) if "min" in rule else None
            high = Decimal(rule["max"]) if "max" in rule else None
            eligible = 0
            for r, cell in cells:
                if _text(cell) == "":
                    continue
                eligible += 1
                number = _as_decimal(cell)
                if number is None or (low is not None and number < low) or (high is not None and number > high):
                    failed.append(r)
            message = f"{len(failed)} value(s) in '{rule['column']}' are not numbers within the allowed range."
        else:
            fmt = rule["format"]
            low = _date(rule["min"], fmt) if "min" in rule else None
            high = _date(rule["max"], fmt) if "max" in rule else None
            eligible = 0
            for r, cell in cells:
                if _text(cell) == "":
                    continue
                eligible += 1
                parsed = _date(cell, fmt)
                if parsed is None or (low is not None and parsed < low) or (high is not None and parsed > high):
                    failed.append(r)
            message = f"{len(failed)} value(s) in '{rule['column']}' are invalid dates or outside the allowed range."
        threshold = Decimal(rule.get("max_failure_percent", "0"))
        if failed and Decimal(len(failed) * 100) > threshold * eligible:
            finding = _finding(index, rule, failed, message)
            if "max_failure_percent" in rule:
                finding.update({"evaluated_count": eligible, "max_failure_percent": str(threshold)})
            findings.append(finding)
    return findings


def blocking(findings: list[dict]) -> list[dict]:
    return [finding for finding in findings if finding["severity"] == "block"]


def _normal_name(name: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", name.casefold())


def match_columns(expected: list[str], actual: list[str]) -> dict[str, dict]:
    """Suggest which input column plays each expected column.

    Exact names win, then names equal after ignoring case/spaces/punctuation, then close
    spellings. Each input column is suggested at most once, and suggestions are never
    applied automatically.
    """
    result: dict[str, dict] = {}
    used: set[str] = set()
    for name in expected:
        if name in actual:
            result[name] = {"suggested": name, "confidence": "exact"}
            used.add(name)
    normal = {}
    for name in actual:
        normal.setdefault(_normal_name(name), []).append(name)
    for name in expected:
        if name in result:
            continue
        options = [item for item in normal.get(_normal_name(name), []) if item not in used]
        if len(options) == 1:
            result[name] = {"suggested": options[0], "confidence": "high"}
            used.add(options[0])
    for name in expected:
        if name in result:
            continue
        free = [item for item in actual if item not in used]
        close = difflib.get_close_matches(_normal_name(name), [_normal_name(item) for item in free], n=2, cutoff=0.75)
        if close:
            candidates = [item for item in free if _normal_name(item) == close[0]]
            if len(candidates) == 1 and (len(close) == 1 or
                    difflib.SequenceMatcher(None, _normal_name(name), close[0]).ratio()
                    - difflib.SequenceMatcher(None, _normal_name(name), close[1]).ratio() >= 0.1):
                result[name] = {"suggested": candidates[0], "confidence": "review"}
                used.add(candidates[0])
                continue
        result[name] = {"suggested": None, "confidence": "none"}
    return result


def _delta(current: int | None, previous: int | None) -> dict | None:
    if not isinstance(current, int) or not isinstance(previous, int):
        return None
    change = current - previous
    percent = None if previous == 0 else round(change * 100 / previous, 1)
    return {"previous": previous, "current": current, "change": change, "percent": percent}


def compare_runs(previous: dict, current: dict) -> dict:
    """Compare two run summaries (input_rows, output_rows, output_columns, quality_findings)."""
    prev_columns = previous.get("output_columns")
    cur_columns = current.get("output_columns") or []
    known = isinstance(prev_columns, list)
    prev_columns = prev_columns if known else []
    comparison = {
        "input_rows": _delta(current.get("input_rows"), previous.get("input_rows")),
        "output_rows": _delta(current.get("output_rows"), previous.get("output_rows")),
        "columns_added": [c for c in cur_columns if c not in prev_columns] if known else [],
        "columns_removed": [c for c in prev_columns if c not in cur_columns],
        "quality_failed_before": len(previous.get("quality_findings") or []),
        "quality_failed_now": len(current.get("quality_findings") or []),
        "same_input": bool(previous.get("input_sha256")) and previous.get("input_sha256") == current.get("input_sha256"),
        "same_workflow_version": previous.get("workflow_version") == current.get("workflow_version"),
    }
    notes = []
    rows = comparison["output_rows"]
    if rows and rows["percent"] is not None and abs(rows["percent"]) >= 20:
        notes.append(f"Output rows changed by {rows['percent']}% compared with the previous run.")
    if comparison["columns_added"] or comparison["columns_removed"]:
        notes.append("The output columns differ from the previous run.")
    if comparison["quality_failed_now"] > comparison["quality_failed_before"]:
        notes.append("More data-quality rules fail than in the previous run.")
    comparison["notes"] = notes
    return comparison


def _keyed_index(table: WorkflowTable, key: str, columns: list[str], label: str):
    key_index = table.columns.index(key)
    positions = [table.columns.index(column) for column in columns]
    result = {}
    for row in table.rows:
        row_key = text_value(row[key_index])
        if not row_key.strip() or row_key in result:
            raise WorkflowValidationError(f"Each {label} must have unique, nonempty keys.")
        result[row_key] = tuple(text_value(row[position]) for position in positions)
    return result


def _keyed_counts(before: dict, after: dict) -> dict:
    shared = before.keys() & after.keys()
    changed = sum(before[row_key] != after[row_key] for row_key in shared)
    return {"added_rows": len(after.keys() - before.keys()), "removed_rows": len(before.keys() - after.keys()),
            "changed_rows": changed, "unchanged_rows": len(shared) - changed}


def compare_output_values(previous: WorkflowTable, current: WorkflowTable, key: str,
                          columns: list[str], include_values: bool = False) -> dict:
    """Compare selected columns by a unique, nonempty key without persisting values."""
    if not isinstance(key, str) or not key or not isinstance(columns, list) or not columns:
        raise WorkflowValidationError("Choose a key and at least one column to compare.")
    if len(columns) > 200 or any(not isinstance(c, str) or not c or c == key for c in columns) or len(set(columns)) != len(columns):
        raise WorkflowValidationError("Choose distinct comparison columns other than the key.")
    for table in (previous, current):
        if key not in table.columns or any(column not in table.columns for column in columns):
            raise WorkflowValidationError("The key and selected columns must exist in both outputs.")

    before = _keyed_index(previous, key, columns, "output")
    after = _keyed_index(current, key, columns, "output")
    shared = before.keys() & after.keys()
    result = _keyed_counts(before, after)
    if include_values:
        changed = [row_key for row_key in shared if before[row_key] != after[row_key]]
        samples = []
        for row_key in sorted(changed)[:20]:
            changes = [
                {"column": column, "before": old[:1000], "after": new[:1000],
                 "truncated": len(old) > 1000 or len(new) > 1000}
                for column, old, new in zip(columns, before[row_key], after[row_key]) if old != new
            ]
            samples.append({"key": row_key[:1000], "key_truncated": len(row_key) > 1000, "changes": changes})
        result["samples"] = samples
        result["samples_truncated"] = len(changed) > len(samples)
    return result


def compare_input_profiles(baseline: WorkflowTable, current: WorkflowTable,
                           mapping: dict[str, str], expected: list[str], key_column: str | None = None) -> dict:
    """Compare bounded, value-free profiles using explicitly selected column mappings."""
    if set(mapping) - set(expected):
        raise WorkflowValidationError("Column mapping contains an unknown workflow column.")
    selected = {column: mapping.get(column, column) for column in expected}
    if len(set(selected.values())) != len(selected):
        raise WorkflowValidationError("Each workflow column must use a different input column.")
    if any(column not in baseline.columns for column in expected):
        raise WorkflowValidationError("The baseline must contain the workflow's original column names.")
    if any(column not in current.columns for column in selected.values()):
        raise WorkflowValidationError("Map each required column before comparing input profiles.")

    def profile(table, column):
        position = table.columns.index(column)
        counts = {"empty": 0, "number": 0, "text": 0, "formula": 0}
        values = Counter()
        numeric = []
        for row in table.rows[:20_000]:
            cell = row[position]
            if isinstance(cell, WorkflowFormula):
                counts["formula"] += 1
                values[("formula", cell.expression)] += 1
            elif not _text(cell):
                counts["empty"] += 1
                values[("empty", text_value(cell))] += 1
            else:
                number = _as_decimal(cell)
                if number is not None:
                    counts["number"] += 1
                    numeric.append(number)
                else:
                    counts["text"] += 1
                values[(type(cell).__name__, text_value(cell))] += 1
        nonempty = [count for (kind, _), count in values.items() if kind not in {"empty", "formula"}]
        numeric_range = (min(numeric), max(numeric)) if numeric and not counts["text"] and not counts["formula"] else None
        return counts, values, len(nonempty), sum(count for count in nonempty if count > 1), numeric_range

    changes = []
    for column, actual in selected.items():
        old, old_values, old_distinct, old_duplicates, old_range = profile(baseline, column)
        new, new_values, new_distinct, new_duplicates, new_range = profile(current, actual)
        values_changed = old_values != new_values
        range_changed = old_range != new_range if old_range is not None and new_range is not None else None
        if old != new or values_changed:
            changes.append({"column": column, "input_column": actual, "baseline": old, "current": new,
                            "baseline_distinct": old_distinct, "current_distinct": new_distinct,
                            "baseline_duplicate_rows": old_duplicates, "current_duplicate_rows": new_duplicates,
                            "values_changed": values_changed, "numeric_range_changed": range_changed})
    result = {"baseline_rows_sampled": min(len(baseline.rows), 20_000),
              "current_rows_sampled": min(len(current.rows), 20_000), "columns": changes}
    if key_column is not None:
        if key_column not in selected:
            raise WorkflowValidationError("Choose a workflow column as the comparison key.")
        columns = [column for column in expected if column != key_column]
        before = _keyed_index(baseline, key_column, columns, "input")
        after = _keyed_index(current, selected[key_column], [selected[column] for column in columns], "input")
        result["row_comparison"] = _keyed_counts(before, after)
    return result
