"""Transformation suggestions for the user to accept or ignore.

Suggestions are derived locally from column shapes only. They contain ready-to-save
steps and counts, never cell values, and nothing is applied unless the user saves it.
"""

from decimal import Decimal, InvalidOperation

from .strict_workflow import WorkflowFormula, WorkflowTable

SAMPLE_ROWS = 20_000
MAX_SUGGESTIONS = 8
_DELIMITERS = [",", ";", "|", " - ", "/"]


def _cell(value) -> str:
    if value is None or isinstance(value, WorkflowFormula):
        return ""
    return value.strip() if isinstance(value, str) else str(value)


def _is_number(text: str) -> bool:
    if len(text) > 60:
        return False
    try:
        number = Decimal(text)
        return number.is_finite() and number.copy_abs() <= Decimal("1e30")
    except InvalidOperation:
        return False


def _free_name(base: str, taken: set[str]) -> str:
    name, counter = base, 2
    while name in taken:
        name, counter = f"{base} {counter}", counter + 1
    taken.add(name)
    return name


def suggest(table: WorkflowTable) -> list[dict]:
    rows = table.rows[:SAMPLE_ROWS]
    if not rows or len(table.columns) > 200:
        return []
    columns = table.columns
    taken = set(columns)
    profile = []
    for index, name in enumerate(columns):
        values = [_cell(row[index]) for row in rows]
        filled = [value for value in values if value]
        distinct = set(filled)
        numeric = bool(filled) and all(_is_number(value) for value in filled)
        profile.append({
            "name": name, "index": index, "blank": len(values) - len(filled), "filled": filled,
            "numeric": numeric, "distinct": len(distinct),
            "exact_empty": sum(row[index] is None or row[index] == "" for row in rows),
            "text_only": all(row[index] is None or isinstance(row[index], str) for row in rows),
            "category": (not numeric and len(filled) >= 4 and 2 <= len(distinct) <= min(20, len(filled) // 2)),
        })
    categories = [item for item in profile if item["category"]]
    numbers = [item for item in profile if item["numeric"] and item["distinct"] > 1]
    out = []
    if len(rows) > 1 and len({tuple(_cell(value) for value in row) for row in rows}) < len(rows):
        out.append({
            "id": "deduplicate", "title": "Remove duplicate rows",
            "reason": f"{len(rows) - len({tuple(_cell(value) for value in row) for row in rows})} rows repeat an earlier row.",
            "step": {"action": "deduplicate", "column": None, "params": {}},
        })
    if categories and numbers:
        cat, num = categories[0], numbers[0]
        out.append({
            "id": "group", "title": f"Total {num['name']} for each {cat['name']}",
            "reason": f"{cat['name']} has {cat['distinct']} distinct values and {num['name']} is numeric. Produces one row per {cat['name']}.",
            "step": {"action": "group_summarize", "column": cat["name"], "params": {"aggregations": [
                {"function": "count", "new_name": _free_name("Rows", set(taken))},
                {"function": "sum", "column": num["name"], "new_name": _free_name(f"Total {num['name']}", set(taken))},
            ]}},
        })
    if len(categories) >= 2 and numbers and categories[1]["distinct"] <= 50:
        row_cat, col_cat, num = categories[0], categories[1], numbers[0]
        out.append({
            "id": "pivot", "title": f"Pivot: {row_cat['name']} down, {col_cat['name']} across",
            "reason": f"Sums {num['name']} for each pair; creates one column per {col_cat['name']} value ({col_cat['distinct']}). A pivot must be the last step.",
            "step": {"action": "pivot", "column": row_cat["name"], "params": {
                "pivot_column": col_cat["name"], "value_column": num["name"], "function": "sum"}},
        })
    text_columns = [item for item in profile if item["text_only"] and not item["numeric"] and item["filled"]]
    if len(text_columns) >= 2 and len(columns) < 200:
        first, second = text_columns[:2]
        out.append({
            "id": "merge", "title": f"Combine {first['name']} and {second['name']}",
            "reason": "Both columns contain text. Review whether combining them is useful.",
            "step": {"action": "merge_columns", "column": [first["name"], second["name"]], "params": {
                "new_name": _free_name("Combined", set(taken)), "separator": " ", "keep_originals": True}},
        })
    empty_column = next((item for item in profile if item["text_only"] and item["exact_empty"]), None)
    if empty_column:
        out.append({
            "id": "replace-empty", "title": f"Mark empty {empty_column['name']} values",
            "reason": f"{empty_column['exact_empty']} sampled cells are exactly empty. Replace them with the literal label Unknown if appropriate.",
            "step": {"action": "replace_values", "column": empty_column["name"], "params": {
                "find": "", "replace": "Unknown", "match": "exact"}},
        })
    numeric_columns = [item for item in profile if item["numeric"]]
    if len(numeric_columns) >= 2 and len(columns) < 200:
        first, second = numeric_columns[:2]
        out.append({
            "id": "calculate", "title": f"Add {first['name']} and {second['name']}",
            "reason": "Both columns contain numeric values. Check that adding them makes sense for your data.",
            "step": {"action": "calculate", "column": None, "params": {
                "new_name": _free_name("Calculated sum", set(taken)), "left": first["name"],
                "op": "add", "right_column": second["name"]}},
        })
    for item in profile:
        if item["numeric"] or not item["filled"]:
            continue
        for delimiter in _DELIMITERS:
            hits = [value for value in item["filled"] if delimiter in value]
            if len(hits) * 2 >= len(item["filled"]) and max(value.count(delimiter) for value in hits) == 1:
                names = [_free_name(f"{item['name']} 1", taken), _free_name(f"{item['name']} 2", taken)]
                out.append({
                    "id": f"split:{item['name']}", "title": f"Split {item['name']} at \"{delimiter.strip() or delimiter}\"",
                    "reason": f"{len(hits)} of {len(item['filled'])} filled values contain the delimiter once.",
                    "step": {"action": "split_column", "column": item["name"], "params": {
                        "delimiter": delimiter, "new_names": names, "keep_original": True}},
                })
                break
    for item in profile:
        if 0 < item["blank"] <= len(rows) // 2:
            out.append({
                "id": f"blank:{item['name']}", "title": f"Remove rows where {item['name']} is empty",
                "reason": f"{item['blank']} of {len(rows)} rows are empty in this column.",
                "step": {"action": "filter_rows", "column": item["name"], "params": {"op": "is_empty", "mode": "remove"}},
            })
            break
    return out[:MAX_SUGGESTIONS]
