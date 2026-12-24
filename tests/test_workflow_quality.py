import pytest
from datetime import date

from fbroom import workflow_quality as quality
from fbroom.strict_workflow import WorkflowFormula, WorkflowTable, WorkflowValidationError

COLUMNS = ["id", "status", "amount"]


def test_financial_rules_compare_exact_totals_and_rows():
    table = WorkflowTable(["sales", "deposits"], [["0.1", "0.10"], ["0.2", "0.19"]])
    rules = quality.validate_rules([
        {"type": "column_compare", "column": "sales", "other_column": "deposits", "operator": "equal", "tolerance": "0.01", "severity": "warn"},
        {"type": "total_matches", "column": "sales", "expected": "0.30"},
        {"type": "total_matches", "column": "sales", "other_column": "deposits", "tolerance": "0.009"},
    ], table.columns)
    findings = quality.evaluate_rules(rules, table)
    assert len(findings) == 1 and findings[0]["type"] == "total_matches"
    assert findings[0]["severity"] == "block"
    assert "0.29" not in repr(findings)
    table.rows[1][1] = "0.18"
    assert quality.evaluate_rules(rules, table)[0]["sample_rows"] == [3]


def test_financial_rules_fail_closed_for_invalid_values_and_settings():
    columns = ["sales", "deposits"]
    rule = {"type": "total_matches", "column": "sales", "expected": "1"}
    for bad in ({"other_column": "deposits"}, {"expected": "1e-100"}, {"tolerance": "-1"}):
        with pytest.raises(WorkflowValidationError):
            quality.validate_rules([{**rule, **bad}], columns)
    checked = quality.validate_rules([rule], columns)
    for value in ("", "NaN", "1e-100", "1e9999999", "-1e9999999", WorkflowFormula("=1")):
        findings = quality.evaluate_rules(checked, WorkflowTable(columns, [[value, "1"]]))
        assert findings[0]["severity"] == "block" and findings[0]["sample_rows"] == [2]
    with pytest.raises(WorkflowValidationError):
        quality.validate_rules([{"type": "total_matches", "column": "sales", "expected": "1e9999999"}], columns)


def test_financial_row_comparison_reports_invalid_and_mismatched_rows():
    table = WorkflowTable(["sales", "deposits"], [["1", "2"], ["secret", "1"], ["3", "3"]])
    rules = quality.validate_rules([{
        "type": "column_compare", "column": "sales", "other_column": "deposits",
        "operator": "equal", "severity": "warn",
    }], table.columns)
    findings = quality.evaluate_rules(rules, table)
    assert len(findings) == 1
    assert findings[0]["severity"] == "warn"
    assert findings[0]["failed_count"] == 2 and findings[0]["sample_rows"] == [2, 3]
    assert "secret" not in repr(findings)


@pytest.mark.parametrize(("operator", "failed_rows"), [
    ("at_most", [4]),
    ("at_least", [2]),
])
def test_financial_row_comparison_uses_direction_and_tolerance(operator, failed_rows):
    table = WorkflowTable(["left", "right"], [["9", "10"], ["10.1", "10"], ["11", "10"]])
    rules = quality.validate_rules([{
        "type": "column_compare", "column": "left", "other_column": "right",
        "operator": operator, "tolerance": "0.1",
    }], table.columns)
    findings = quality.evaluate_rules(rules, table)
    assert findings[0]["sample_rows"] == failed_rows


def test_rules_are_validated_strictly():
    ok = quality.validate_rules([
        {"type": "not_empty", "column": "id"},
        {"type": "number_range", "column": "amount", "min": 0, "max": "100.5", "severity": "warn"},
    ], COLUMNS)
    assert ok[0]["severity"] == "block" and ok[1]["max"] == "100.5"
    bad = [
        [{"type": "script", "column": "id"}],
        [{"type": "unique", "column": "missing"}],
        [{"type": "unique", "column": "id", "extra": 1}],
        [{"type": "unique", "column": "id", "severity": "ignore"}],
        [{"type": "number_range", "column": "amount"}],
        [{"type": "number_range", "column": "amount", "min": 5, "max": 1}],
        [{"type": "number_range", "column": "amount", "min": "1e999"}],
        [{"type": "min_rows", "value": True}],
        [{"type": "allowed_values", "column": "status", "values": []}],
    ]
    for rules in bad:
        with pytest.raises(WorkflowValidationError):
            quality.validate_rules(rules, COLUMNS)
    with pytest.raises(WorkflowValidationError):
        quality.validate_rules([{"type": "min_rows", "value": 1}] * 51, COLUMNS)


def test_findings_report_rows_and_counts_but_never_values():
    table = WorkflowTable(COLUMNS, [
        ["1", "open", "5"], ["1", "weird-secret", "500"], ["", "closed", "abc"],
        ["3", "open", WorkflowFormula("=A1")],
    ])
    rules = quality.validate_rules([
        {"type": "not_empty", "column": "id"},
        {"type": "unique", "column": "id", "severity": "warn"},
        {"type": "allowed_values", "column": "status", "values": ["open", "closed"]},
        {"type": "number_range", "column": "amount", "min": 0, "max": 100},
        {"type": "min_rows", "value": 10},
    ], COLUMNS)
    findings = quality.evaluate_rules(rules, table)
    assert [(f["type"], f["failed_count"], f["sample_rows"]) for f in findings] == [
        ("not_empty", 1, [4]), ("unique", 2, [2, 3]), ("allowed_values", 1, [3]),
        ("number_range", 2, [3, 4]), ("min_rows", 0, []),
    ]
    assert "weird-secret" not in repr(findings)
    assert len(quality.blocking(findings)) == 4


def test_date_rules_and_failure_thresholds():
    table = WorkflowTable(["when"], [["29/02/2024"], ["31/02/2024"], ["01/03/2024"], [date(2024, 3, 2)], [""]])
    rule = {"type": "date_range", "column": "when", "format": "DD/MM/YYYY",
            "min": "01/01/2024", "max": "31/12/2024", "max_failure_percent": "25"}
    assert quality.evaluate_rules(quality.validate_rules([rule], ["when"]), table) == []
    rule["max_failure_percent"] = "24.99"
    findings = quality.evaluate_rules(quality.validate_rules([rule], ["when"]), table)
    assert findings[0]["failed_count"] == 1 and findings[0]["sample_rows"] == [3]
    assert findings[0]["evaluated_count"] == 4
    for bad in ({**rule, "format": "guess"}, {**rule, "min": "31/02/2024"},
                {**rule, "min": "31/12/2024", "max": "01/01/2024"},
                {**rule, "max_failure_percent": 101}, {**rule, "formula_policy": "other"}):
        with pytest.raises(WorkflowValidationError):
            quality.validate_rules([bad], ["when"])


def test_formula_results_and_unknown_policy_are_per_rule():
    table = WorkflowTable(["amount"], [[WorkflowFormula("=2+2")], [WorkflowFormula("=A1/0")], ["8"]])
    base = {"type": "number_range", "column": "amount", "min": 5}
    old_rule = quality.validate_rules([base], table.columns)
    assert quality.evaluate_rules(old_rule, table, {(2, 1): 4}) == []
    rule = quality.validate_rules([{**base, "formula_policy": "warn"}], table.columns)
    findings = quality.evaluate_rules(rule, table, {(2, 1): 4})
    assert [(item["severity"], item["sample_rows"]) for item in findings] == [("warn", [3]), ("block", [2])]
    rule = quality.validate_rules([{**base, "formula_policy": "block", "max_failure_percent": 100}], table.columns)
    findings = quality.evaluate_rules(rule, table, {(2, 1): 4})
    assert len(findings) == 1 and findings[0]["severity"] == "block" and findings[0]["sample_rows"] == [3]


def test_match_columns_suggests_without_ambiguity():
    result = quality.match_columns(
        ["Customer ID", "email", "Amount"], ["customer_id", "Email Address", "amnt", "Amount", "x"])
    assert result["Amount"] == {"suggested": "Amount", "confidence": "exact"}
    assert result["Customer ID"] == {"suggested": "customer_id", "confidence": "high"}
    assert result["email"]["suggested"] is None
    ambiguous = quality.match_columns(["name"], ["Name", "NAME"])
    assert ambiguous["name"]["suggested"] is None


def test_run_comparison_flags_large_changes_and_unknown_history():
    previous = {"input_rows": 100, "output_rows": 100, "output_columns": ["a"], "input_sha256": "x", "workflow_version": 1}
    current = {"input_rows": 50, "output_rows": 50, "output_columns": ["a", "b"], "input_sha256": "y",
               "workflow_version": 2, "quality_findings": [{}]}
    result = quality.compare_runs(previous, current)
    assert result["output_rows"] == {"previous": 100, "current": 50, "change": -50, "percent": -50.0}
    assert result["columns_added"] == ["b"] and not result["same_input"] and not result["same_workflow_version"]
    assert len(result["notes"]) == 3
    legacy = quality.compare_runs({"output_rows": 3}, {"output_rows": 3, "output_columns": ["a"]})
    assert legacy["columns_added"] == [] and legacy["notes"] == []


def test_output_value_comparison_requires_unique_keys_and_explicit_reveal():
    before = WorkflowTable(["id", "value"], [["1", "secret"], ["2", "unchanged"], ["3", "removed"]])
    after = WorkflowTable(["id", "value"], [["1", "new"], ["2", "unchanged"], ["4", "added"]])
    counts = quality.compare_output_values(before, after, "id", ["value"])
    assert counts == {"added_rows": 1, "removed_rows": 1, "changed_rows": 1, "unchanged_rows": 1}
    assert "secret" not in repr(counts)
    revealed = quality.compare_output_values(before, after, "id", ["value"], True)
    assert revealed["samples"][0]["changes"][0]["before"] == "secret"
    for bad in (WorkflowTable(["id", "value"], [["", "x"]]),
                WorkflowTable(["id", "value"], [["1", "x"], ["1", "y"]])):
        with pytest.raises(WorkflowValidationError, match="unique, nonempty"):
            quality.compare_output_values(before, bad, "id", ["value"])
    with pytest.raises(WorkflowValidationError, match="both outputs"):
        quality.compare_output_values(before, after, "id", ["missing"])
    with pytest.raises(WorkflowValidationError, match="Formula"):
        quality.compare_output_values(before, WorkflowTable(["id", "value"], [["1", WorkflowFormula("=1")]]), "id", ["value"])


def test_input_profile_compares_chosen_mapping_without_values():
    baseline = WorkflowTable(["amount"], [["1"], ["2"], [""]])
    current = WorkflowTable(["renamed"], [["secret"], ["3"], [""]])
    result = quality.compare_input_profiles(baseline, current, {"amount": "renamed"}, ["amount"])
    assert result["columns"][0]["baseline"] == {"empty": 1, "number": 2, "text": 0, "formula": 0}
    assert result["columns"][0]["current"] == {"empty": 1, "number": 1, "text": 1, "formula": 0}
    assert "secret" not in repr(result)
    with pytest.raises(WorkflowValidationError, match="Map each"):
        quality.compare_input_profiles(baseline, current, {}, ["amount"])


def test_input_profile_detects_distributions_and_optional_keyed_changes():
    baseline = WorkflowTable(["id", "amount"], [["1", "10"], ["2", "10"], ["3", "20"], ["4", "30"]])
    current = WorkflowTable(["key", "renamed"], [["2", "10"], ["1", "15"], ["4", "30"], ["5", "20"]])
    result = quality.compare_input_profiles(baseline, current, {"id": "key", "amount": "renamed"}, ["id", "amount"], "id")
    amount = next(item for item in result["columns"] if item["column"] == "amount")
    assert amount["baseline"] == amount["current"]
    assert (amount["baseline_distinct"], amount["current_distinct"]) == (3, 4)
    assert (amount["baseline_duplicate_rows"], amount["current_duplicate_rows"]) == (2, 0)
    assert amount["values_changed"] and not amount["numeric_range_changed"]
    assert result["row_comparison"] == {"added_rows": 1, "removed_rows": 1, "changed_rows": 1, "unchanged_rows": 2}
    assert "'15'" not in repr(result)
    reordered = WorkflowTable(baseline.columns, list(reversed(baseline.rows)))
    assert quality.compare_input_profiles(baseline, reordered, {}, baseline.columns, "id")["row_comparison"]["changed_rows"] == 0


def test_input_profile_sampling_and_invalid_keyed_rows():
    baseline = WorkflowTable(["id", "value"], [[str(i), "secret"] for i in range(20_001)])
    current = WorkflowTable(["id", "value"], [*baseline.rows[:20_000], ["20000", "different"]])
    result = quality.compare_input_profiles(baseline, current, {}, baseline.columns, "id")
    assert result["baseline_rows_sampled"] == result["current_rows_sampled"] == 20_000
    assert result["columns"] == [] and result["row_comparison"]["changed_rows"] == 1
    for bad in (WorkflowTable(baseline.columns, [["", "x"]]),
                WorkflowTable(baseline.columns, [["1", "x"], ["1", "y"]])):
        with pytest.raises(WorkflowValidationError, match="unique, nonempty"):
            quality.compare_input_profiles(baseline, bad, {}, baseline.columns, "id")
    with pytest.raises(WorkflowValidationError, match="Formula"):
        quality.compare_input_profiles(baseline, WorkflowTable(baseline.columns, [["1", WorkflowFormula("=1")]]), {}, baseline.columns, "id")
