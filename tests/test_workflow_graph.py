import pytest

from fbroom import strict_workflow, workflow_graph


class Budget:
    def add(self, table, byte_count):
        assert byte_count > 0


def test_forks_can_be_transformed_rejoined_and_exposed_as_named_outputs():
    graph = {
        "nodes": [
            {"id": "east", "type": "transform", "input": "main",
             "step": {"action": "filter_rows", "column": "region", "params": {"op": "equals", "mode": "keep", "value": "East"}}},
            {"id": "west", "type": "transform", "input": "main",
             "step": {"action": "filter_rows", "column": "region", "params": {"op": "equals", "mode": "keep", "value": "West"}}},
            {"id": "joined", "type": "join", "left": "east", "right": "input2", "left_key": "id", "right_key": "id", "join_type": "left"},
        ],
        "outputs": [{"name": "east-report", "node": "joined", "rules": []},
                    {"name": "west-report", "node": "west", "rules": []}],
    }
    checked = workflow_graph.validate(graph, {"main": ["id", "region"], "input2": ["id", "value"]})
    result, steps = workflow_graph.execute(checked, {
        "main": strict_workflow.WorkflowTable(["id", "region"], [["1", "East"], ["2", "West"]]),
        "input2": strict_workflow.WorkflowTable(["id", "value"], [["1", "private"]]),
    }, Budget())
    assert result["east-report"].rows == [["1", "East", "1", "private"]]
    assert result["west-report"].rows == [["2", "West"]]
    assert [item["branch"] for item in steps] == ["east", "west", "joined"]


def test_graph_rejects_bad_references_unsafe_names_and_invalid_rules():
    for graph in (
        {"nodes": [], "outputs": [{"name": "../x", "node": "main", "rules": []}]},
        {"nodes": [], "outputs": [{"name": "X", "node": "missing", "rules": []}]},
        {"nodes": [], "outputs": [{"name": "X", "node": "main", "rules": [{"type": "unique", "column": "missing"}]}]},
        {"nodes": [], "outputs": [{"name": "X", "node": "main", "rules": [{"type": []}]}]},
        {"nodes": [], "outputs": [{"name": "X", "node": "main", "rules": [{"type": "min_rows", "value": 1, "severity": []}]}]},
        {"nodes": [], "outputs": [{"name": "X", "node": "main", "rules": []}, {"name": "x", "node": "main", "rules": []}]},
        {"nodes": [{"id": "a", "type": "transform", "input": "b", "step": {}}],
         "outputs": [{"name": "X", "node": "a", "rules": []}]},
    ):
        with pytest.raises(strict_workflow.WorkflowValidationError):
            workflow_graph.validate(graph, {"main": ["id"]})


def test_named_outputs_count_toward_the_processing_budget_even_without_nodes():
    class LimitedBudget:
        def __init__(self):
            self.count = 0

        def add(self, table, byte_count):
            self.count += 1
            if self.count > 1:
                raise strict_workflow.WorkflowValidationError("Too many outputs")

    graph = {"nodes": [], "outputs": [
        {"name": "first", "node": "main", "rules": []},
        {"name": "second", "node": "main", "rules": []},
    ]}
    with pytest.raises(strict_workflow.WorkflowValidationError, match="Too many outputs"):
        workflow_graph.execute(graph, {"main": strict_workflow.WorkflowTable(["id"], [["1"]])}, LimitedBudget())
