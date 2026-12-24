"""Value-free, explicitly committed reconciliation of workflow output snapshots."""

import hashlib
import json

from . import strict_workflow, workflow_quality

MAX_ROWS = 10000
MAX_FILES = 200


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def preview(ledger, scope, key, file_id, table=None):
    if scope not in {"file", "global"} or not isinstance(key, str) or not key or len(key) > 200:
        raise strict_workflow.WorkflowValidationError("Choose a supported ledger scope and output key.")
    if not isinstance(file_id, str) or not file_id or len(file_id) > 255 or any(c in file_id for c in "/\\\x00"):
        raise strict_workflow.WorkflowValidationError("Invalid reconciliation input name.")
    if ledger and (ledger["scope"] != scope or ledger["key"] != key):
        raise strict_workflow.WorkflowValidationError("The ledger scope and key cannot be changed after its first commit.")
    files = dict(ledger["files"]) if ledger else {}
    file_id = file_id.casefold()
    before = files.get(file_id, {})
    if table is None:
        if file_id not in files:
            raise strict_workflow.WorkflowValidationError("The ledger does not contain this input.")
        del files[file_id]
        after = {}
        columns = ledger["columns"]
    else:
        if key not in table.columns:
            raise strict_workflow.WorkflowValidationError("The selected key is not in this output.")
        if ledger and table.columns != ledger["columns"]:
            raise strict_workflow.WorkflowValidationError("Output columns changed; this ledger cannot compare the result.")
        if len(table.rows) > MAX_ROWS:
            raise strict_workflow.WorkflowValidationError("The ledger is limited to 200 inputs and 10,000 rows.")
        columns = table.columns
        index = workflow_quality._keyed_index(table, key, columns, "output")
        after = {_digest(row_key): _digest(row) for row_key, row in index.items()}
        if len(after) != len(index):
            raise strict_workflow.WorkflowValidationError("Could not uniquely represent the output keys.")
        files[file_id] = after
    if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_ROWS:
        raise strict_workflow.WorkflowValidationError("The ledger is limited to 200 inputs and 10,000 rows.")
    if scope == "global":
        seen = set()
        for entries in files.values():
            if seen.intersection(entries):
                raise strict_workflow.WorkflowValidationError("A key already exists in another ledger input.")
            seen.update(entries)
    return ({"scope": scope, "key": key, "columns": columns, "files": files},
            workflow_quality._keyed_counts(before, after))
