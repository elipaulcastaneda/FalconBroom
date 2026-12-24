import pytest

from fbroom import workflow_financial_matching as matching
from fbroom.strict_workflow import WorkflowFormula, WorkflowTable, WorkflowValidationError


def test_one_to_one_matching_reports_both_sides_without_values():
    left = WorkflowTable(["id", "amount"], [["1", "10.10"], ["2", "7"], ["2", "8"], ["3", "bad-secret"], ["", "4"]])
    right = WorkflowTable(["key", "total"], [["1", "10.00"], ["4", "3"], ["5", "1"], ["5", "2"]])
    rule = {"left_amount": "amount", "right_amount": "total", "tolerance": "0.01", "severity": "warn"}
    finding = matching.evaluate(rule, left, right, "id", "key")[0]
    assert finding["severity"] == "warn"
    assert finding["counts"] == {
        "left_blank_keys": 1, "right_blank_keys": 0, "left_duplicate_rows": 2, "right_duplicate_rows": 2,
        "left_invalid_amounts": 1, "right_invalid_amounts": 0, "left_unmatched_keys": 2,
        "right_unmatched_keys": 2, "amount_differences": 1,
    }
    assert "bad-secret" not in repr(finding)


def test_matching_tolerance_and_invalid_values():
    rule = {"left_amount": "amount", "right_amount": "amount", "tolerance": "0.01", "severity": "block"}
    left = WorkflowTable(["id", "amount"], [["a", "0.3"]])
    right = WorkflowTable(["id", "amount"], [["a", "0.29"]])
    assert matching.evaluate(rule, left, right, "id", "id") == []
    right.rows[0][1] = WorkflowFormula("=1")
    assert matching.evaluate(rule, left, right, "id", "id")[0]["counts"]["right_invalid_amounts"] == 1
    with pytest.raises(WorkflowValidationError):
        matching.validate({**rule, "tolerance": "1e9999999"}, left.columns, right.columns)
