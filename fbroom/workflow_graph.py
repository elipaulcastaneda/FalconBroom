"""Validated branching for reusable workflow tables."""

import re

from . import strict_workflow, workflow_quality

MAX_NODES = 30
MAX_OUTPUTS = 10
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,39}\Z")


def validate(graph, anchors):
    if not isinstance(graph, dict) or set(graph) != {"nodes", "outputs"}:
        raise strict_workflow.WorkflowValidationError("Provide branch nodes and named outputs.")
    nodes, outputs = graph["nodes"], graph["outputs"]
    if not isinstance(nodes, list) or len(nodes) > MAX_NODES:
        raise strict_workflow.WorkflowValidationError(f"Choose at most {MAX_NODES} branch nodes.")
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= MAX_OUTPUTS:
        raise strict_workflow.WorkflowValidationError(f"Choose 1 to {MAX_OUTPUTS} named outputs.")
    tables = {name: strict_workflow.WorkflowTable(columns, []) for name, columns in anchors.items()}
    for node in nodes:
        if not isinstance(node, dict):
            raise strict_workflow.WorkflowValidationError("Invalid branch node.")
        name, kind = node.get("id"), node.get("type")
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name) or name in tables:
            raise strict_workflow.WorkflowValidationError("Branch identifiers must be unique and use letters, numbers, underscores or hyphens.")
        if kind == "transform" and set(node) == {"id", "type", "input", "step"}:
            source = node["input"]
            if not isinstance(source, str) or source not in tables:
                raise strict_workflow.WorkflowValidationError("A branch references an unavailable earlier stage.")
            if not isinstance(node["step"], dict):
                raise strict_workflow.WorkflowValidationError("A branch requires a valid transformation.")
            if node["step"].get("action") == "pivot":
                raise strict_workflow.WorkflowValidationError("Pivots are not supported within a branching graph.")
            columns = strict_workflow.output_columns([node["step"]], tables[source].columns)
            tables[name] = strict_workflow.WorkflowTable(columns, [])
        elif kind == "join" and set(node) == {"id", "type", "left", "right", "left_key", "right_key", "join_type"}:
            left, right = node["left"], node["right"]
            if not isinstance(left, str) or not isinstance(right, str) or left not in tables or right not in tables:
                raise strict_workflow.WorkflowValidationError("A join must reference earlier stages.")
            if any(not isinstance(node[field], str) for field in ("left_key", "right_key", "join_type")):
                raise strict_workflow.WorkflowValidationError("A join requires valid keys and a join type.")
            tables[name], _ = strict_workflow.join_tables(
                tables[left], tables[right], node["left_key"], node["right_key"], node["join_type"],
                right_prefix=f"{name}.",
            )
        else:
            raise strict_workflow.WorkflowValidationError("Invalid branch node settings.")
    seen = set()
    checked_outputs = []
    for output in outputs:
        if not isinstance(output, dict) or set(output) != {"name", "node", "rules"}:
            raise strict_workflow.WorkflowValidationError("Invalid named output.")
        name, node = output["name"], output["node"]
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name) or name.casefold() in seen:
            raise strict_workflow.WorkflowValidationError("Output names must be distinct and use letters, numbers, underscores or hyphens.")
        if not isinstance(node, str) or node not in tables:
            raise strict_workflow.WorkflowValidationError("An output references an unavailable stage.")
        seen.add(name.casefold())
        checked_outputs.append({"name": name, "node": node, "rules": workflow_quality.validate_rules(output["rules"], tables[node].columns)})
    if sum(len(item["rules"]) for item in checked_outputs) > workflow_quality.MAX_RULES:
        raise strict_workflow.WorkflowValidationError("Too many output quality rules.")
    return {"nodes": nodes, "outputs": checked_outputs}


def execute(graph, anchors, budget):
    tables = dict(anchors)
    results = []
    for node in graph["nodes"]:
        if node["type"] == "transform":
            result, steps = strict_workflow.apply_steps(tables[node["input"]], [node["step"]])
            results.extend({**step, "branch": node["id"]} for step in steps)
        else:
            result, details = strict_workflow.join_tables(
                tables[node["left"]], tables[node["right"]], node["left_key"], node["right_key"],
                node["join_type"], right_prefix=f"{node['id']}.",
            )
            results.append({**details, "branch": node["id"]})
        data = strict_workflow.write_csv(result)
        if len(data) > 20 * 1024 * 1024:
            raise strict_workflow.WorkflowValidationError("A branch output exceeds the supported size.")
        budget.add(result, len(data))
        tables[node["id"]] = result
    outputs = {}
    for item in graph["outputs"]:
        table = tables[item["node"]]
        data = strict_workflow.write_csv(table)
        if len(data) > 20 * 1024 * 1024:
            raise strict_workflow.WorkflowValidationError("A named output exceeds the supported size.")
        budget.add(table, len(data))
        outputs[item["name"]] = table
    return outputs, results
