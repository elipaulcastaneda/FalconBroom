"""One-to-one, value-free checks for financial inputs."""

from collections import Counter
from decimal import localcontext

from . import strict_workflow, workflow_quality


def validate(rule, left_columns, right_columns):
    if not isinstance(rule, dict) or set(rule) != {"left_amount", "right_amount", "tolerance", "severity"}:
        raise strict_workflow.WorkflowValidationError("Choose both amount columns, a tolerance, and a severity.")
    if (not isinstance(rule["left_amount"], str) or not isinstance(rule["right_amount"], str)
            or rule["left_amount"] not in left_columns or rule["right_amount"] not in right_columns):
        raise strict_workflow.WorkflowValidationError("The financial amount columns must exist in their respective inputs.")
    if not isinstance(rule["severity"], str) or rule["severity"] not in {"warn", "block"}:
        raise strict_workflow.WorkflowValidationError("Financial matching must warn or block.")
    try:
        tolerance = workflow_quality._financial_decimal(rule["tolerance"])
        if tolerance < 0:
            raise ValueError("Negative tolerance")
    except ValueError as error:
        raise strict_workflow.WorkflowValidationError("Choose a nonnegative financial tolerance.") from error
    return {**rule, "tolerance": str(tolerance)}


def evaluate(rule, left, right, left_key, right_key):
    rule = validate(rule, left.columns, right.columns)
    if left_key not in left.columns or right_key not in right.columns:
        raise strict_workflow.WorkflowValidationError("The financial matching keys must exist in their respective inputs.")

    def index(table, key, amount):
        key_pos, amount_pos = table.columns.index(key), table.columns.index(amount)
        entries, blank, invalid = {}, [], []
        keys = [strict_workflow.text_value(row[key_pos]) for row in table.rows]
        counts = Counter(key for key in keys if key.strip())
        duplicate = [row for row, key in enumerate(keys, 2) if key.strip() and counts[key] > 1]
        for row_number, (row, key) in enumerate(zip(table.rows, keys), 2):
            if not key.strip():
                blank.append(row_number)
                continue
            try:
                value = workflow_quality._financial_decimal(row[amount_pos])
            except ValueError:
                invalid.append(row_number)
                continue
            if counts[key] == 1:
                entries[key] = (row_number, value)
        return entries, blank, duplicate, invalid, set(counts)

    lrows, lblank, lduplicates, linvalid, lkeys = index(left, left_key, rule["left_amount"])
    rrows, rblank, rduplicates, rinvalid, rkeys = index(right, right_key, rule["right_amount"])
    left_only, right_only = lkeys - rkeys, rkeys - lkeys
    mismatched = []
    with localcontext() as context:
        context.prec = 50
        tolerance = workflow_quality._financial_decimal(rule["tolerance"])
        for key in lrows.keys() & rrows.keys():
            if abs(lrows[key][1] - rrows[key][1]) > tolerance:
                mismatched.append(lrows[key][0])
    counts = {
        "left_blank_keys": len(lblank), "right_blank_keys": len(rblank),
        "left_duplicate_rows": len(lduplicates), "right_duplicate_rows": len(rduplicates),
        "left_invalid_amounts": len(linvalid), "right_invalid_amounts": len(rinvalid),
        "left_unmatched_keys": len(left_only), "right_unmatched_keys": len(right_only),
        "amount_differences": len(mismatched),
    }
    if not any(counts.values()):
        return []
    failed_left = sorted(set(lblank + lduplicates + linvalid + mismatched +
                             [lrows[key][0] for key in left_only if key in lrows]))
    return [{
        "rule_index": None, "type": "financial_match", "severity": rule["severity"],
        "column": rule["left_amount"], "failed_count": sum(counts.values()),
        "sample_rows": failed_left[:workflow_quality.MAX_SAMPLE_ROWS], "counts": counts,
        "message": "Financial matching found missing or duplicate keys, invalid amounts, or differences; review the counts.",
    }]
