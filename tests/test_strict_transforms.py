import pytest

from fbroom import strict_workflow as wf
from fbroom import workflow_suggestions
from fbroom.strict_workflow import WorkflowTable, WorkflowValidationError


def run(columns, rows, *steps):
    table, results = wf.apply_steps(WorkflowTable(columns, [list(r) for r in rows]), list(steps))
    return table, results


def step(action, column=None, **params):
    return {"action": action, "column": column, "params": params}


def test_filter_replace_split_merge():
    rows = [["Ann Lee", "NY;US", "5", " x "], ["Bob", "", "20", "y"], ["Cy Dee", "LA;US", "abc", ""]]
    cols = ["name", "place", "qty", "note"]
    table, _ = run(cols, rows, step("filter_rows", "qty", op="greater_than", value="4", mode="keep"))
    assert [r[0] for r in table.rows] == ["Ann Lee", "Bob"]
    table, _ = run(cols, rows, step("filter_rows", "note", op="is_empty", mode="remove"))
    assert len(table.rows) == 2
    table, _ = run(cols, rows, step("filter_rows", "name", op="in_list", values=["bob"], ignore_case=True))
    assert table.rows == [rows[1]]
    table, results = run(cols, rows, step("replace_values", ["note", "name"], find="y", replace="Z", match="contains", ignore_case=True))
    assert table.rows[1][3] == "Z" and results[0]["changed"] >= 1
    table, _ = run(cols, rows, step("replace_values", "place", find="", replace="n/a"))
    assert table.rows[1][1] == "n/a"
    table, _ = run(cols, rows, step("split_column", "place", delimiter=";", new_names=["city", "country"]))
    assert table.columns == ["name", "city", "country", "qty", "note"] and table.rows[1][1:3] == ["", ""]
    table, _ = run(cols, rows, step("split_column", "name", delimiter=" ", new_names=["first", "last"], keep_original=True))
    assert table.columns[:3] == ["name", "first", "last"] and table.rows[1][1:3] == ["Bob", ""]
    table, _ = run(cols, rows, step("merge_columns", ["name", "place"], new_name="label", separator=" | "))
    assert table.columns == ["label", "qty", "note"] and table.rows[1][0] == "Bob"
    assert table.rows[0][0] == "Ann Lee | NY;US"


def test_source_replace_is_literal_and_changes_only_first_occurrence():
    rows = [["A.A.A"], ["a.a"], [""], [None]]
    table, results = run(["name"], rows, step("replace", "name", old=".", new="$1"))
    assert table.rows == [["A$1A.A"], ["a$1a"], [""], [None]]
    assert results[0]["changed"] == 2
    table, _ = run(["name"], [["aaa"], [""]], step("replace", "name", old="", new="X"))
    assert table.rows == [["Xaaa"], ["X"]]
    with pytest.raises(WorkflowValidationError):
        run(["name"], [["a"]], step("replace", "name", old="a", new="b", extra=True))
    with pytest.raises(WorkflowValidationError):
        run(["name"], [["a"]], step("replace", "name", old="a", new=None))


def test_source_regex_mapping_and_compound_condition_are_bounded():
    cols = ["name", "status", "amount"]
    rows = [["12345-6789", "new", "10"], ["54321-1234", "old", "5"]]
    table, _ = run(cols, rows,
        step("regex_replace", "name", pattern=r"^(\d{5})-\d{4}$", replace=r"\1"),
        step("map", "status", mapping={"new": "Open"}),
        step("conditional", "status", value="Review", condition={"op": "and", "conds": [
            {"column": "status", "op": "==", "value": "Open"},
            {"column": "amount", "op": ">=", "value": 10},
        ]}),
    )
    assert table.rows == [["12345", "Review", "10"], ["54321", "old", "5"]]
    with pytest.raises(WorkflowValidationError, match="unsupported regular expression"):
        run(cols, rows, step("regex_replace", "name", pattern=r"(?=1)", replace="x"))
    with pytest.raises(WorkflowValidationError, match="missing regular expression group"):
        run(cols, rows, step("regex_replace", "name", pattern="a", replace=r"\1"))
    with pytest.raises(WorkflowValidationError):
        run(cols, rows, step("conditional", "status", value="x", condition={"column": "missing", "op": "==", "value": "a"}))


def test_source_cast_stops_on_invalid_values_and_normalizes_output():
    table, _ = run(["v"], [["10.00"], ["-2"], [""]], step("cast", "v", to="int"))
    assert table.rows == [["10"], ["-2"], [""]]
    table, _ = run(["v"], [["12/31/2025"]], step("cast", "v", to="date", fmt="%m/%d/%Y"))
    assert table.rows == [["2025-12-31"]]
    with pytest.raises(WorkflowValidationError, match="row 3"):
        run(["v"], [["2"], ["2.5"]], step("cast", "v", to="int"))
    with pytest.raises(WorkflowValidationError, match="row 2"):
        run(["v"], [["2025-02-30"]], step("cast", "v", to="date", fmt="%Y-%m-%d"))


def test_imputation_uses_blank_and_explicit_markers_and_supports_grouped_and_regression():
    cols = ["group", "x", "y"]
    rows = [["a", "1", "2"], ["a", "2", "4"], ["a", "3", "NA"], ["b", "4", "8"], ["b", "5", "10"], ["b", "6", ""]]
    table, _ = run(cols, rows, step("impute", "y", strategy="mean", group_by="group", treat_as_missing=["NA"]))
    assert table.rows[2][2] == "3" and table.rows[5][2] == "9"
    table, _ = run(cols, rows, step("impute", "y", strategy="regression", sources=["x"], group_by="group", treat_as_missing=["NA"]))
    assert abs(float(table.rows[2][2]) - 6) < 1e-10
    assert abs(float(table.rows[5][2]) - 12) < 1e-10
    table, _ = run(cols, rows, step("impute", "y", strategy="from_column", source="x", treat_as_missing=["NA"]))
    assert table.rows[2][2] == "3" and table.rows[5][2] == "6"
    with pytest.raises(WorkflowValidationError, match="independent"):
        run(cols, [["a", "1", "2"], ["a", "1", "4"], ["a", "1", ""]],
            step("impute", "y", strategy="regression", sources=["x"]))
    with pytest.raises(WorkflowValidationError, match="only linear"):
        run(cols, rows, step("impute", "y", strategy="regression", sources=["x"], model="ridge"))


def test_source_conditional_assignment_and_expansion_rejection():
    condition = {"column": "amount", "op": ">", "value": 10}
    action = step("conditional", None, condition=condition, action_text="set status to review")
    table, _ = run(["amount", "status"], [["11", "new"], ["5", "new"]], action)
    assert table.rows == [["11", "review"], ["5", "new"]]
    with pytest.raises(WorkflowValidationError, match="expanded conditional"):
        run(["amount", "status"], [["11", "new"]],
            step("conditional", "status", value="review", condition=condition), action)
    with pytest.raises(WorkflowValidationError, match="only conditional"):
        run(["amount", "status"], [], step("conditional", None, condition=condition, action_text="normalize status"))


def test_advanced_actions_reject_unbounded_numbers_and_malformed_conditions():
    for value in ("1e-999999999", "1e999999999"):
        with pytest.raises(WorkflowValidationError, match="bounded"):
            run(["v"], [[value]], step("cast", "v", to="float"))
    with pytest.raises(WorkflowValidationError):
        run(["v"], [["x"]], step("conditional", "v", value="y",
                                  condition={"column": [], "op": "==", "value": "x"}))
    with pytest.raises(WorkflowValidationError, match="coercion"):
        run(["v"], [["bad"]], step("cast", "v", to="int", errors="coerce"))


def test_advanced_output_limits_and_zero_width_regex(monkeypatch):
    from fbroom import workflow_source_actions

    table, _ = run(["v"], [["ab"]], step("regex_replace", "v", pattern="^|$", replace="x"))
    assert table.rows == [["xabx"]]
    monkeypatch.setattr(workflow_source_actions, "_MAX_OUTPUT", 10)
    for action in (
        step("map", "v", mapping={"x": "123456"}),
        step("conditional", "v", condition={"column": "v", "op": "==", "value": "x"}, value="123456"),
        step("regex_replace", "v", pattern="x", replace="123456"),
    ):
        with pytest.raises(WorkflowValidationError, match="size"):
            run(["v"], [["x"], ["x"]], action)
    with pytest.raises(WorkflowValidationError, match="size"):
        run(["v", "other"], [["x", "123456"]], step("map", "v", mapping={"x": "12345"}))


def test_imputation_edge_cases_and_regression_workload():
    rows = [["", "2"], ["a", "4"], ["b", "6"], ["", "8"]]
    table, _ = run(["v", "other"], rows, step("impute", "v", strategy="ffill"))
    assert [row[0] for row in table.rows] == ["", "a", "b", "b"]
    table, _ = run(["v", "other"], rows, step("impute", "v", strategy="mode"))
    assert [row[0] for row in table.rows] == ["a", "a", "b", "a"]
    table, _ = run(["v", "other"], [["", "2"], ["", "6"]],
                   step("impute", "v", strategy="row_mean", sources=["other"]))
    assert table.rows == [["2", "2"], ["6", "6"]]
    with pytest.raises(WorkflowValidationError, match="no usable"):
        run(["v"], [[""]], step("impute", "v", strategy="mean"))
    with pytest.raises(WorkflowValidationError, match="workload"):
        run(["g", "x", "y"], [[str(i), "1", ""] for i in range(257)],
            step("impute", "y", strategy="regression", sources=["x"], group_by="g"))


def test_calculate_group_and_pivot():
    cols = ["region", "kind", "qty", "price"]
    rows = [["W", "a", "2", "1.5"], ["W", "b", "3", ""], ["E", "a", "4", "2.25"], ["E", "a", "0", "1"]]
    table, _ = run(cols, rows, step("calculate", None, new_name="total", left="qty", op="multiply", right_column="price", decimals=2))
    assert [r[4] for r in table.rows] == ["3.00", "", "9.00", "0.00"]
    table, _ = run(cols, rows, step("calculate", None, new_name="half", left="qty", op="divide", right_value="0.5"))
    assert [r[4] for r in table.rows] == ["4", "6", "8", "0"]
    table, _ = run(cols, rows, step("calculate", None, new_name="ratio", left="price", op="divide", right_column="qty"))
    assert table.rows[3][4] == "" and table.rows[0][4] == "0.75"
    table, _ = run(cols, rows, step("group_summarize", "region", aggregations=[
        {"function": "count", "new_name": "n"}, {"function": "sum", "column": "qty", "new_name": "q"},
        {"function": "average", "column": "price", "new_name": "p"}]))
    assert table.columns == ["region", "n", "q", "p"] and table.rows == [["W", "2", "5", "1.5"], ["E", "2", "4", "1.625"]]
    table, _ = run(cols, rows, step("pivot", "region", pivot_column="kind", value_column="qty", function="sum"))
    assert table.columns == ["region", "a", "b"] and table.rows == [["W", "2", "3"], ["E", "4", ""]]
    with pytest.raises(WorkflowValidationError):
        run(cols, [["W", "a", "x", "1"]], step("group_summarize", "region", aggregations=[{"function": "sum", "column": "qty", "new_name": "q"}]))


def test_validation_rejects_unsafe_settings():
    cols = ["a", "b"]
    bad = [
        step("filter_rows", "a", op="equals"),
        step("filter_rows", "a", op="greater_than", value="1e999"),
        step("filter_rows", ["a", "b"], op="is_empty"),
        step("replace_values", "a", find="", replace="x", match="contains"),
        step("split_column", "a", delimiter="", new_names=["x", "y"]),
        step("split_column", "a", delimiter=",", new_names=["b", "y"]),
        step("merge_columns", "a", new_name="m"),
        step("calculate", None, new_name="a", left="a", op="add", right_value=1),
        step("calculate", None, new_name="c", left="a", op="divide", right_value=0),
        step("calculate", None, new_name="c", left="a", op="pow", right_value=2),
        step("calculate", None, new_name="c", left="a", op="add", right_value=1, right_column="b"),
        step("group_summarize", "a", aggregations=[{"function": "sum", "column": "a", "new_name": "s"}]),
        step("pivot", "a", pivot_column="a", function="count"),
        step("script", "a"),
    ]
    for item in bad:
        with pytest.raises(WorkflowValidationError):
            wf.validate_steps([item], cols)
    with pytest.raises(WorkflowValidationError):
        wf.validate_steps([step("pivot", "a", pivot_column="b", function="count"), step("normalize", "a")], cols)
    assert wf.output_columns([step("split_column", "a", delimiter=",", new_names=["x", "y"]), step("rename", "x", new_name="z")], cols) == ["z", "y", "b"]


def test_pivot_value_limit_and_calculation_overflow():
    rows = [[str(i), "v"] for i in range(60)]
    with pytest.raises(WorkflowValidationError):
        run(["k", "x"], rows, step("pivot", "x", pivot_column="k", function="count"))
    with pytest.raises(WorkflowValidationError):
        run(["a", "b"], [["1e29", "1e29"]] * 1, step("calculate", None, new_name="c", left="a", op="multiply", right_column="b"))


def test_suggestions_cover_new_actions_without_exposing_values_or_crowding_them_out():
    columns = ["first", "last", "qty", "price"] + [f"split{i}" for i in range(10)]
    rows = [
        ["SecretAlice", "SecretJones", "2", "3"] + ["a,b"] * 10,
        ["SecretBob", "", "4", "5"] + ["c,d"] * 10,
        ["SecretAlice", "SecretJones", "2", "3"] + ["a,b"] * 10,
        ["SecretBob", "SecretJones", "4", "5"] + ["c,d"] * 10,
    ]
    table = WorkflowTable(columns, rows)
    suggestions = workflow_suggestions.suggest(table)
    by_action = {item["step"]["action"]: item for item in suggestions}
    assert {"merge_columns", "replace_values", "calculate"} <= by_action.keys()
    assert len(suggestions) <= workflow_suggestions.MAX_SUGGESTIONS
    assert "Secret" not in str(suggestions)
    for action in ("merge_columns", "replace_values", "calculate"):
        proposed = by_action[action]["step"]
        wf.validate_steps([proposed], columns)
        result, _ = run(columns, rows, proposed)
        if action == "merge_columns":
            assert result.rows[0][0] == "SecretAlice SecretJones"
            assert result.columns[1:3] == ["first", "last"]
        elif action == "replace_values":
            assert result.rows[1][1] == "Unknown"
        else:
            assert result.rows[0][-1] == "5"
    assert rows[1][1] == ""


def test_suggestions_do_not_propose_invalid_numeric_or_non_text_replacement():
    table = WorkflowTable(["text", "raw", "a", "b"], [["x", 3, "1e10000000", "2"], ["y", None, "1e10000000", "3"]])
    steps = [item["step"] for item in workflow_suggestions.suggest(table)]
    assert all(item["action"] != "replace_values" for item in steps)
    calculations = [item for item in steps if item["action"] == "calculate"]
    assert all("a" not in (item["params"]["left"], item["params"]["right_column"]) for item in calculations)
