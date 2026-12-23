"""Conservative XLSX handling for reusable workflows."""

import io
import re
import warnings
import zipfile
from bisect import bisect_left, bisect_right
from datetime import date, datetime, time
from xml.etree import ElementTree

from openpyxl import load_workbook
from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.utils import column_index_from_string, get_column_letter, coordinate_to_tuple, range_boundaries

from .strict_formula import CELL_REFERENCE as _CELL_REFERENCE, calculate_caches, sheet_key
from .strict_workflow import WorkflowFormula, WorkflowStructuralEdit, WorkflowTable, WorkflowValidationError


_MAX_BYTES = 20 * 1024 * 1024
_MAX_UNCOMPRESSED = 64 * 1024 * 1024
_MEMBERS = {
    "[Content_Types].xml", "_rels/.rels", "docProps/app.xml",
    "docProps/core.xml", "xl/theme/theme1.xml", "xl/styles.xml",
    "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/sharedStrings.xml",
}
_SHEET_ELEMENTS = {
    "worksheet", "sheetPr", "outlinePr", "pageSetUpPr", "dimension",
    "sheetViews", "sheetView", "selection", "pane", "sheetFormatPr",
    "cols", "col", "sheetData", "row", "c", "v", "is", "t", "f",
    "pageMargins", "pageSetup", "printOptions", "mergeCells", "mergeCell", "tableParts", "tablePart",
}
_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_MC_IGNORABLE = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable"
_EXCEL_DESCENT_NS = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac"
_EXCEL_REVISION_NS = "http://schemas.microsoft.com/office/spreadsheetml/2014/revision"
_EXCEL_IGNORABLE_NAMESPACES = {
    _EXCEL_DESCENT_NS, _EXCEL_REVISION_NS,
    "http://schemas.microsoft.com/office/spreadsheetml/2015/revision2",
    "http://schemas.microsoft.com/office/spreadsheetml/2016/revision3",
}
_SAFE_FORMULA_FUNCTIONS = {
    "SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA", "IF", "IFERROR",
    "AND", "OR", "NOT", "ABS", "ROUND", "ROUNDUP", "ROUNDDOWN",
    "SUMIF", "SUMIFS", "COUNTIF", "COUNTIFS", "AVERAGEIF", "AVERAGEIFS",
    "LEFT", "RIGHT", "MID", "LEN", "LOWER", "UPPER", "TRIM", "CONCATENATE",
    "SUBSTITUTE", "TEXT", "VALUE", "IFNA", "ISBLANK", "ISNUMBER", "ISTEXT",
    "ISERROR", "ISNA",
}
def _adjust_reference_axis(first: int, last: int | None, edits: list[WorkflowStructuralEdit],
                           limit: int) -> tuple[int, int | None]:
    for edit in edits:
        if edit.action == "insert":
            position = edit.positions[0]
            if position <= first:
                first += 1
                if last is not None:
                    last += 1
            elif last is not None and position <= last:
                last += 1
        elif last is None:
            position = bisect_left(edit.positions, first)
            if position < len(edit.positions) and edit.positions[position] == first:
                raise WorkflowValidationError("A formula references a row or column that this edit would remove.")
            first -= position
        else:
            first -= bisect_left(edit.positions, first)
            last -= bisect_right(edit.positions, last)
            if first > last:
                raise WorkflowValidationError("A formula range would be entirely removed by this edit.")
        if first < 1 or first > limit or (last is not None and (last < 1 or last > limit)):
            raise WorkflowValidationError("A formula reference would exceed the worksheet limits.")
    return first, last


def _adjust_formula_references(expression: str, sheet_name: str,
                               row_edits: list[WorkflowStructuralEdit],
                               column_edits: list[WorkflowStructuralEdit],
                               current_sheet: str | None = None,
                               sheet_names: set[str] | None = None) -> str:
    if len(expression) > 8192:
        raise WorkflowValidationError("A formula is too long to adjust safely.")
    try:
        tokens = Tokenizer(f"={expression}").items
    except TokenizerError as error:
        raise WorkflowValidationError("A formula cannot be safely adjusted for structural edits.") from error
    pieces = []
    for token in tokens:
        value = token.value
        if token.type == "FUNC" and token.subtype == "OPEN":
            if value[:-1].upper() not in _SAFE_FORMULA_FUNCTIONS:
                raise WorkflowValidationError("A formula uses a function that cannot be safely adjusted for structural edits.")
        elif token.type == "ARRAY":
            raise WorkflowValidationError("Array formula expressions cannot be adjusted for structural edits.")
        elif token.type == "OPERAND" and token.subtype == "ERROR":
            raise WorkflowValidationError("Formula errors cannot be safely adjusted for structural edits.")
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            match = _CELL_REFERENCE.fullmatch(value)
            if not match:
                raise WorkflowValidationError("A formula contains a reference that cannot be safely adjusted.")
            quoted, plain, ca, col, ra, row, ca2, col2, ra2, row2 = match.groups()
            name = quoted.replace("''", "'") if quoted else plain
            if name is not None and sheet_names is not None and sheet_key(name) not in sheet_names:
                raise WorkflowValidationError("A formula contains an unsupported worksheet reference.")
            target = name if name is not None else (current_sheet or sheet_name)
            if len(row) > 7 or (row2 and len(row2) > 7):
                raise WorkflowValidationError("A formula contains an invalid cell reference.")
            first = int(row)
            last = int(row2) if row2 else first
            first_column = column_index_from_string(col.upper())
            last_column = column_index_from_string(col2.upper()) if col2 else first_column
            if (first > 1_048_576 or last > 1_048_576 or first > last
                    or first_column > 16_384 or last_column > 16_384 or last_column < first_column):
                raise WorkflowValidationError("A formula contains an invalid cell reference.")
            if sheet_key(target) != sheet_key(sheet_name):
                pieces.append(value)
                continue
            new_first, new_last = _adjust_reference_axis(first, last if row2 else None, row_edits, 1_048_576)
            new_first_column, new_last_column = _adjust_reference_axis(
                first_column, last_column if row2 else None, column_edits, 16_384,
            )
            prefix = value[:value.rfind("!") + 1] if name is not None else ""
            if row2:
                value = (f"{prefix}{ca}{get_column_letter(new_first_column)}{ra}{new_first}:"
                         f"{ca2}{get_column_letter(new_last_column)}{ra2}{new_last}")
            else:
                value = f"{prefix}{ca}{get_column_letter(new_first_column)}{ra}{new_first}"
        pieces.append(value)
    return "".join(pieces)


def _validate_structural_edits(original_rows: list[int], original_columns: list[int],
                               row_ids: list[int | None], column_ids: list[int | None],
                               edits: list[WorkflowStructuralEdit]) -> None:
    rows: list[int | None] = list(original_rows)
    columns: list[int | None] = list(original_columns)
    if len(edits) > 100:
        raise WorkflowValidationError("The workbook has too many structural edits.")
    for edit in edits:
        if not isinstance(edit, WorkflowStructuralEdit) or edit.axis not in {"row", "column"}:
            raise WorkflowValidationError("The workbook structural edit history is invalid.")
        target, base = (rows, 2) if edit.axis == "row" else (columns, 1)
        positions = edit.positions
        if (not positions or any(type(pos) is not int for pos in positions)
                or tuple(sorted(set(positions))) != positions):
            raise WorkflowValidationError("The workbook structural edit history is invalid.")
        if edit.action == "insert":
            if len(positions) != 1 or not base <= positions[0] <= len(target) + base:
                raise WorkflowValidationError("The workbook structural edit history is invalid.")
            target.insert(positions[0] - base, None)
        elif edit.action == "delete":
            if positions[0] < base or positions[-1] >= len(target) + base:
                raise WorkflowValidationError("The workbook structural edit history is invalid.")
            removed = set(positions)
            target[:] = [value for index, value in enumerate(target, start=base) if index not in removed]
        else:
            raise WorkflowValidationError("The workbook structural edit history is invalid.")
    if rows != row_ids or columns != column_ids:
        raise WorkflowValidationError("The workbook structural edit history does not match the output.")


def _shared_strings(archive):
    root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
    if root.tag != f"{{{_MAIN_NS}}}sst":
        raise WorkflowValidationError("Invalid shared strings.")
    values = []
    for entry in root:
        if entry.tag != f"{{{_MAIN_NS}}}si" or len(entry) != 1 or entry[0].tag != f"{{{_MAIN_NS}}}t" or len(entry[0]):
            raise WorkflowValidationError("Rich or unsupported shared strings are not supported.")
        values.append(entry[0].text or "")
    return values


def _sheet_paths(archive):
    workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
    relationships = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {}
    for relation in relationships.findall(f"{{{_PACKAGE_REL_NS}}}Relationship"):
        if relation.get("Type") == f"{_REL_NS}/worksheet":
            target = relation.get("Target", "")
            if relation.get("TargetMode") or not re.fullmatch(r"/?xl/worksheets/sheet[1-9][0-9]*\.xml|worksheets/sheet[1-9][0-9]*\.xml", target):
                raise WorkflowValidationError("This workbook has unsupported worksheet relationships.")
            targets[relation.get("Id")] = target.lstrip("/") if target.startswith("/") or target.startswith("xl/") else f"xl/{target}"
    result = {}
    for sheet in workbook.findall(f"{{{_MAIN_NS}}}sheets/{{{_MAIN_NS}}}sheet"):
        name, target = sheet.get("name"), targets.get(sheet.get(f"{{{_REL_NS}}}id"))
        if not name or not target or name in result or target in result.values():
            raise WorkflowValidationError("This workbook has ambiguous worksheet relationships.")
        result[name] = target
    if not result:
        raise WorkflowValidationError("This workbook contains no supported worksheets.")
    if len({name.casefold() for name in result}) != len(result):
        raise WorkflowValidationError("This workbook has ambiguous worksheet names.")
    return result


def _table_ranges(archive, paths):
    names = set(archive.namelist())
    table_files = {name for name in names if re.fullmatch(r"xl/tables/table[1-9][0-9]*\.xml", name)}
    rel_files = {name for name in names if re.fullmatch(r"xl/worksheets/_rels/sheet[1-9][0-9]*\.xml\.rels", name)}
    used_tables = set()
    used_rels = set()
    table_names = set()
    table_ids = set()
    result = {}
    for path in paths.values():
        sheet = ElementTree.fromstring(archive.read(path))
        containers = sheet.findall(f"{{{_MAIN_NS}}}tableParts")
        parts = sheet.findall(f"{{{_MAIN_NS}}}tableParts/{{{_MAIN_NS}}}tablePart")
        if (len(containers) > 1 or (containers and containers[0].get("count") != str(len(parts)))
                or len(sheet.findall(f".//{{{_MAIN_NS}}}tablePart")) != len(parts)):
            raise WorkflowValidationError("The worksheet contains invalid table references.")
        rel_path = path.replace("xl/worksheets/", "xl/worksheets/_rels/") + ".rels"
        if not parts:
            if rel_path in rel_files:
                raise WorkflowValidationError("This worksheet has unsupported relationships.")
            continue
        if rel_path not in rel_files:
            raise WorkflowValidationError("The worksheet table relationships are missing.")
        used_rels.add(rel_path)
        rels = ElementTree.fromstring(archive.read(rel_path))
        if rels.tag != f"{{{_PACKAGE_REL_NS}}}Relationships":
            raise WorkflowValidationError("Invalid worksheet table relationships.")
        targets = {}
        for relation in rels:
            target = relation.get("Target", "")
            if (relation.tag != f"{{{_PACKAGE_REL_NS}}}Relationship"
                    or relation.get("Type") != f"{_REL_NS}/table" or relation.get("TargetMode")
                    or not re.fullmatch(r"(?:\.\./tables/|/xl/tables/)table[1-9][0-9]*\.xml", target)):
                raise WorkflowValidationError("This worksheet has unsupported relationships.")
            ident = relation.get("Id")
            if not ident or ident in targets:
                raise WorkflowValidationError("The worksheet table relationships are ambiguous.")
            targets[ident] = f"xl/tables/{target.rsplit('/', 1)[-1]}"
        ids = [part.get(f"{{{_REL_NS}}}id") for part in parts]
        if len(ids) != len(set(ids)) or set(ids) != set(targets):
            raise WorkflowValidationError("The worksheet table relationships are ambiguous.")
        ranges = []
        for ident in ids:
            target = targets[ident]
            if target not in table_files or target in used_tables:
                raise WorkflowValidationError("The workbook contains an invalid table relationship.")
            used_tables.add(target)
            table = ElementTree.fromstring(archive.read(target))
            allowed = {"table", "autoFilter", "tableColumns", "tableColumn", "tableStyleInfo"}
            if (table.tag != f"{{{_MAIN_NS}}}table"
                    or any(not item.tag.startswith(f"{{{_MAIN_NS}}}")
                           or item.tag.split("}", 1)[1] not in allowed for item in table.iter())):
                raise WorkflowValidationError("This workbook contains an unsupported table feature.")
            attrs = {
                "table": {"id", "name", "displayName", "ref", "headerRowCount", "totalsRowCount", "totalsRowShown", "tableType"},
                "autoFilter": {"ref"}, "tableColumns": {"count"}, "tableColumn": {"id", "name"},
                "tableStyleInfo": {"name", "showFirstColumn", "showLastColumn", "showRowStripes", "showColumnStripes"},
            }
            if any(set(element.attrib) - attrs[element.tag.split("}", 1)[1]] for element in table.iter()):
                raise WorkflowValidationError("This workbook contains unsupported table settings.")
            table_id, table_name = table.get("id"), table.get("displayName")
            if (not table_id or not table_id.isdigit() or table_id in table_ids or not table_name
                    or table_name.casefold() in table_names or table.get("name") != table_name
                    or table.get("tableType", "worksheet") != "worksheet"):
                raise WorkflowValidationError("The workbook contains ambiguous table metadata.")
            table_ids.add(table_id)
            table_names.add(table_name.casefold())
            reference = table.get("ref", "")
            if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}", reference):
                raise WorkflowValidationError("The workbook contains an invalid table range.")
            left, top, right, bottom = range_boundaries(reference)
            columns = table.findall(f"{{{_MAIN_NS}}}tableColumns/{{{_MAIN_NS}}}tableColumn")
            container = table.find(f"{{{_MAIN_NS}}}tableColumns")
            column_names = [column.get("name") for column in columns]
            column_ids = [column.get("id") for column in columns]
            filters = table.findall(f"{{{_MAIN_NS}}}autoFilter")
            if (left > right or top >= bottom or right > 200 or bottom > 100_001
                    or len(columns) != right - left + 1 or table.get("headerRowCount", "1") != "1"
                    or table.get("totalsRowCount", "0") != "0" or table.get("totalsRowShown", "0") in {"1", "true"}
                    or container is None or container.get("count") != str(len(columns))
                    or len(table.findall(f"{{{_MAIN_NS}}}tableColumns")) != 1
                    or len(table.findall(f"{{{_MAIN_NS}}}tableStyleInfo")) > 1
                    or any(not name for name in column_names) or len(set(column_names)) != len(column_names)
                    or any(not ident or not ident.isdigit() for ident in column_ids) or len(set(column_ids)) != len(column_ids)
                    or len(filters) > 1 or (filters and filters[0].get("ref") != reference)
                    or any(not (right < old_left or old_right < left or bottom < old_top or old_bottom < top)
                           for old_left, old_top, old_right, old_bottom in ranges)):
                raise WorkflowValidationError("This workbook contains an unsupported table layout.")
            ranges.append((left, top, right, bottom))
        result[path] = ranges
    if used_tables != table_files or used_rels != rel_files:
        raise WorkflowValidationError("This workbook has unreferenced table parts.")
    return result


def _sheet_ignorable_namespaces(data, sheet):
    value = sheet.get(_MC_IGNORABLE)
    if value is None:
        return []
    prefixes = {}
    for event, item in ElementTree.iterparse(io.BytesIO(data), events=("start-ns", "start")):
        if event == "start":
            break
        prefix, namespace = item
        prefixes[prefix] = namespace
    names = value.split()
    if (not names or len(names) != len(set(names))
            or any(prefixes.get(name) not in _EXCEL_IGNORABLE_NAMESPACES for name in names)):
        raise WorkflowValidationError("This worksheet contains unsupported compatibility settings.")
    return [prefixes[name] for name in names]


def _read_book(data: bytes):
    if len(data) > _MAX_BYTES:
        raise WorkflowValidationError("The workbook exceeds the supported size.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = [item.filename for item in members]
            if len(names) != len(set(names)) or any(
                name not in _MEMBERS and not re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]*\.xml|xl/worksheets/_rels/sheet[1-9][0-9]*\.xml\.rels|xl/tables/table[1-9][0-9]*\.xml", name)
                for name in names
            ):
                raise WorkflowValidationError("This workbook contains unsupported features or sheets.")
            if sum(item.file_size for item in members) > _MAX_UNCOMPRESSED:
                raise WorkflowValidationError("The expanded workbook exceeds the supported size.")
            for member in members:
                if member.flag_bits & 1 or member.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
                    raise WorkflowValidationError("This workbook uses unsupported ZIP encryption or compression.")
                content = archive.read(member)
                if b"\x00" in content or b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
                    raise WorkflowValidationError("This workbook contains unsupported XML.")
            paths = _sheet_paths(archive)
            _table_ranges(archive, paths)
            if "xl/sharedStrings.xml" in names:
                _shared_strings(archive)
            if {name for name in names if re.fullmatch(r"xl/worksheets/sheet[1-9][0-9]*\.xml", name)} != set(paths.values()):
                raise WorkflowValidationError("This workbook has unreferenced worksheets.")
            for path in paths.values():
                content = archive.read(path)
                sheet = ElementTree.fromstring(content)
                ignorable = _sheet_ignorable_namespaces(content, sheet)
                for element in sheet.iter():
                    if not element.tag.startswith(f"{{{_MAIN_NS}}}") or element.tag.split("}", 1)[1] not in _SHEET_ELEMENTS:
                        raise WorkflowValidationError("This worksheet contains unsupported features.")
                    if any(key.startswith("{") and not key.startswith("{http://www.w3.org/XML/1998/namespace}")
                           and not (element.tag == f"{{{_MAIN_NS}}}tablePart" and key == f"{{{_REL_NS}}}id")
                           and not (element is sheet and key == _MC_IGNORABLE)
                           and not (element is sheet and key == f"{{{_EXCEL_REVISION_NS}}}uid"
                                    and _EXCEL_REVISION_NS in ignorable)
                           and not (element.tag in {f"{{{_MAIN_NS}}}row", f"{{{_MAIN_NS}}}sheetFormatPr"}
                                    and key == f"{{{_EXCEL_DESCENT_NS}}}dyDescent"
                                    and _EXCEL_DESCENT_NS in ignorable)
                           for key in element.attrib):
                        raise WorkflowValidationError("This worksheet contains unsupported attributes.")
                merged = set()
                for item in sheet.findall(f"{{{_MAIN_NS}}}mergeCells/{{{_MAIN_NS}}}mergeCell"):
                    reference = item.get("ref", "")
                    if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}", reference):
                        raise WorkflowValidationError("The worksheet contains invalid merged cells.")
                    left, top, right, bottom = range_boundaries(reference)
                    if (left > right or top > bottom or right > 200 or bottom > 100_001
                            or len(merged) + (right - left + 1) * (bottom - top + 1) > 1_000_000):
                        raise WorkflowValidationError("The worksheet contains invalid or excessive merged cells.")
                    for row in range(top, bottom + 1):
                        for column in range(left, right + 1):
                            if (row, column) in merged:
                                raise WorkflowValidationError("The worksheet contains overlapping merged cells.")
                            merged.add((row, column))
                cells = sheet.findall(f".//{{{_MAIN_NS}}}c")
                coordinates = [cell.get("r") for cell in cells]
                if any(not coordinate for coordinate in coordinates) or len(coordinates) != len(set(coordinates)):
                    raise WorkflowValidationError("This worksheet contains ambiguous cell references.")
                for coordinate in coordinates:
                    if coordinate is None:
                        raise WorkflowValidationError("This worksheet contains invalid cell references.")
                    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", coordinate)
                    if (not match or column_index_from_string(match.group(1)) > 16384
                            or int(match.group(2)) > 1048576):
                        raise WorkflowValidationError("This worksheet contains invalid cell references.")
                if (any(len(cell.findall(f"{{{_MAIN_NS}}}f")) > 1 or len(cell.findall(f"{{{_MAIN_NS}}}v")) > 1
                        for cell in cells)
                        or len(sheet.findall(f".//{{{_MAIN_NS}}}f")) != sum(
                            len(cell.findall(f"{{{_MAIN_NS}}}f")) for cell in cells)):
                    raise WorkflowValidationError("This worksheet contains ambiguous formula data.")
                for formula in sheet.findall(f".//{{{_MAIN_NS}}}f"):
                    if formula.attrib or not formula.text:
                        raise WorkflowValidationError("Shared, array, and other special formulas are not supported.")
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                book = load_workbook(io.BytesIO(data), data_only=False, keep_links=False)
            if caught:
                book.close()
                raise WorkflowValidationError("This workbook contains unsupported features.")
    except WorkflowValidationError:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, OSError, ElementTree.ParseError) as error:
        raise WorkflowValidationError("The workbook is malformed or unsupported.") from error
    if set(book.sheetnames) != set(paths) or book.defined_names:
        book.close()
        raise WorkflowValidationError("Use a workbook without defined names or unsupported sheets.")
    for sheet in book.worksheets:
        for table in sheet.tables.values():
            left, top, right, _ = range_boundaries(table.ref)
            if [sheet.cell(top, column).value for column in range(left, right + 1)] != [column.name for column in table.tableColumns]:
                book.close()
                raise WorkflowValidationError("Excel table headers do not match their metadata.")
    return book


def list_sheets(data: bytes) -> list[str]:
    book = _read_book(data)
    try:
        return book.sheetnames
    finally:
        book.close()


def read_xlsx(data: bytes, sheet_name: str | None = None) -> WorkflowTable:
    book = _read_book(data)
    try:
        if sheet_name is None and len(book.worksheets) != 1:
            raise WorkflowValidationError("Select a worksheet for this workbook.")
        if sheet_name is not None and sheet_name not in book.sheetnames:
            raise WorkflowValidationError("The selected worksheet was not found.")
        sheet = book[sheet_name] if sheet_name is not None else book.worksheets[0]
        if sheet.max_column > 200 or sheet.max_row > 100_001 or sheet.max_row * sheet.max_column > 1_000_000:
            raise WorkflowValidationError("The workbook has too many rows, columns, or cells.")
        values = []
        for row in sheet.iter_rows(min_row=1, max_row=sheet.max_row, max_col=sheet.max_column):
            output = []
            for cell in row:
                if cell.data_type == "f":
                    if not isinstance(cell.value, str):
                        raise WorkflowValidationError("This workbook contains an unsupported formula.")
                    output.append(WorkflowFormula(cell.value))
                    continue
                if cell.data_type not in {"s", "inlineStr", "n", "b", "d"}:
                    raise WorkflowValidationError("Error cells are not supported.")
                output.append(cell.value)
            values.append(output)
        if not values or not values[0] or any(not isinstance(name, str) or not name.strip() for name in values[0]):
            raise WorkflowValidationError("Every workbook column must have a non-empty text header.")
        if len(set(values[0])) != len(values[0]):
            raise WorkflowValidationError("The workbook contains duplicate column names.")
        return WorkflowTable(columns=values[0], rows=values[1:], row_ids=list(range(2, len(values) + 1)),
                             column_ids=list(range(1, len(values[0]) + 1)))
    finally:
        book.close()


def validate_xlsx_steps(steps, data: bytes | None = None):
    from .workflow_source_actions import ACTIONS

    if any(step.get("action") not in {"normalize", "rename", "deduplicate", "drop_column", "delete_row", "delete_rows_where", "insert_row", "insert_column"} | ACTIONS for step in steps):
        raise WorkflowValidationError("This workbook workflow contains an unsupported action.")


def count_formulas(data: bytes) -> int:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return sum(
            len(ElementTree.fromstring(archive.read(path)).findall(f".//{{{_MAIN_NS}}}f"))
            for path in _sheet_paths(archive).values()
        )


def quality_formula_values(data: bytes, sheet_name: str | None) -> dict[tuple[int, int], int]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        paths = _sheet_paths(archive)
        if sheet_name is None:
            if len(paths) != 1:
                raise WorkflowValidationError("Select a worksheet for this workbook.")
            sheet_name = next(iter(paths))
        if sheet_name not in paths:
            raise WorkflowValidationError("The selected worksheet was not found.")
        sheets = {name: ElementTree.fromstring(archive.read(path)) for name, path in paths.items()}
        for root in sheets.values():
            for cell in root.findall(f".//{{{_MAIN_NS}}}c"):
                if cell.find(f"{{{_MAIN_NS}}}f") is not None:
                    cached = cell.find(f"{{{_MAIN_NS}}}v")
                    if cached is not None:
                        cell.remove(cached)
        calculate_caches(sheets)
        values = {}
        for cell in sheets[sheet_name].findall(f".//{{{_MAIN_NS}}}c"):
            if cell.find(f"{{{_MAIN_NS}}}f") is None:
                continue
            cached = cell.find(f"{{{_MAIN_NS}}}v")
            if cached is not None and cached.text is not None:
                coordinate = cell.get("r")
                if coordinate is None:
                    raise WorkflowValidationError("The workbook contains an invalid cell reference.")
                values[coordinate_to_tuple(coordinate)] = int(cached.text)
        return values


def formula_cache_details(data: bytes, sheet_name: str | None = None) -> tuple[int, int, dict[tuple[int, int], int], list[dict[str, str]]]:
    total = calculated = 0
    preview = {}
    uncalculated = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        paths = _sheet_paths(archive)
        if sheet_name is None and len(paths) == 1:
            sheet_name = next(iter(paths))
        for name, path in paths.items():
            sheet = ElementTree.fromstring(archive.read(path))
            for cell in sheet.findall(f".//{{{_MAIN_NS}}}c"):
                if cell.find(f"{{{_MAIN_NS}}}f") is None:
                    continue
                coordinate = cell.get("r")
                if coordinate is None:
                    raise WorkflowValidationError("The output workbook contains an invalid cell reference.")
                total += 1
                cached = cell.find(f"{{{_MAIN_NS}}}v")
                if cached is not None and cached.text is not None:
                    calculated += 1
                    if name == sheet_name:
                        row, column = coordinate_to_tuple(coordinate)
                        if 2 <= row <= 6:
                            preview[(row, column)] = int(cached.text)
                elif len(uncalculated) < 20:
                    uncalculated.append({"sheet": name, "cell": coordinate})
    return total, calculated, preview, uncalculated


def _write_cell_value(cell, value):
    from .workflow_source_actions import _excel_scalar

    for child in list(cell):
        cell.remove(child)
    if value is None:
        cell.attrib.pop("t", None)
        return 128
    if isinstance(value, str):
        if len(value) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value):
            raise WorkflowValidationError("Workbook text contains unsupported characters or exceeds Excel's cell limit.")
        cell.set("t", "inlineStr")
        inline = ElementTree.SubElement(cell, f"{{{_MAIN_NS}}}is")
        text = ElementTree.SubElement(inline, f"{{{_MAIN_NS}}}t")
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        text.text = value
        return 6 * len(value.encode("utf-8")) + 128
    if isinstance(value, bool):
        cell.set("t", "b")
        encoded = "1" if value else "0"
    elif isinstance(value, (int, float)):
        cell.set("t", "n")
        encoded = str(_excel_scalar(value))
    elif isinstance(value, (date, datetime, time)):
        if isinstance(value, (datetime, time)) and (value.tzinfo is not None or value.microsecond % 1000):
            raise WorkflowValidationError("Excel dates cannot contain timezones or sub-millisecond precision.")
        cell.set("t", "d")
        encoded = value.isoformat()
    else:
        raise WorkflowValidationError("The workbook contains an unsupported changed cell type.")
    ElementTree.SubElement(cell, f"{{{_MAIN_NS}}}v").text = encoded
    return len(encoded) + 128


def _add_cell_changes(sheet, changes, expansion_bound):
    data_element = sheet.find(f"{{{_MAIN_NS}}}sheetData")
    if data_element is None:
        raise WorkflowValidationError("The worksheet has no data.")
    rows_by_number = {}
    for row in data_element:
        reference = row.get("r", "")
        if row.tag != f"{{{_MAIN_NS}}}row" or not reference.isdigit() or int(reference) in rows_by_number:
            raise WorkflowValidationError("The worksheet has invalid row references.")
        rows_by_number[int(reference)] = row
    modified_rows = set()
    for coordinate, value in changes.items():
        row_number, _ = coordinate_to_tuple(coordinate)
        row = rows_by_number.get(row_number)
        if row is None:
            row = ElementTree.SubElement(data_element, f"{{{_MAIN_NS}}}row", {"r": str(row_number)})
            rows_by_number[row_number] = row
        cell = next((item for item in row if item.get("r") == coordinate), None)
        if cell is None:
            cell = ElementTree.SubElement(row, f"{{{_MAIN_NS}}}c", {"r": coordinate})
        elif len(cell) or cell.tag != f"{{{_MAIN_NS}}}c":
            raise WorkflowValidationError("The workbook contains an unexpected populated cell.")
        expansion_bound += _write_cell_value(cell, value)
        if expansion_bound > _MAX_UNCOMPRESSED:
            raise WorkflowValidationError("The output workbook exceeds the supported size.")
        modified_rows.add(row_number)
    for row_number in modified_rows:
        row = rows_by_number[row_number]
        if any(cell.tag != f"{{{_MAIN_NS}}}c" or not cell.get("r") for cell in row):
            raise WorkflowValidationError("The worksheet contains invalid cell references.")
        row[:] = sorted(row, key=lambda cell: coordinate_to_tuple(cell.get("r"))[1])
    data_element[:] = sorted(data_element, key=lambda row: int(row.get("r")))
    return expansion_bound


def write_xlsx(data: bytes, original: WorkflowTable, output: WorkflowTable, sheet_name: str | None = None) -> bytes:
    original_columns = list(range(1, len(original.columns) + 1))
    original_rows = list(range(2, len(original.rows) + 2))
    column_ids = output.column_ids if output.column_ids is not None else original_columns
    row_ids = output.row_ids if output.row_ids is not None else original_rows
    kept_columns = [column for column in column_ids if column is not None]
    kept_rows = [row for row in row_ids if row is not None]
    if (len(column_ids) != len(output.columns) or kept_columns != sorted(set(kept_columns))
            or any(column < 1 or column > len(original.columns) for column in kept_columns)):
        raise WorkflowValidationError("Workbook column identities are invalid.")
    if (len(row_ids) != len(output.rows) or kept_rows != sorted(set(kept_rows))
            or any(row < 2 or row > len(original.rows) + 1 for row in kept_rows)):
        raise WorkflowValidationError("Workbook row identities are invalid.")
    column_structural = column_ids != original_columns
    row_structural = row_ids != original_rows
    structural = row_structural or column_structural
    if structural and (original.row_ids != original_rows or original.column_ids != original_columns
                       or output.row_ids is None or output.column_ids is None):
        raise WorkflowValidationError("Workbook row or column identities are unavailable.")
    if (not output.columns or any(not isinstance(name, str) or not name.strip() for name in output.columns)
            or len(set(output.columns)) != len(output.columns)):
        raise WorkflowValidationError("The output workbook has invalid column names.")
    if len(output.rows) > 100_000 or len(output.columns) > 200 or (len(output.rows) + 1) * len(output.columns) > 1_000_000:
        raise WorkflowValidationError("The output workbook has too many rows, columns, or cells.")
    changes = {}
    inserted_changes = {}
    for row_index, after in enumerate([output.columns, *output.rows], start=1):
        if len(after) != len(column_ids):
            raise WorkflowValidationError("The workbook layout cannot change.")
        source_row = 1 if row_index == 1 else row_ids[row_index - 2]
        for output_column, (column_index, new) in enumerate(zip(column_ids, after), start=1):
            if source_row is None or column_index is None:
                if row_index > 1 and new is not None:
                    inserted_changes[f"{get_column_letter(output_column)}{row_index}"] = new
                continue
            old = original.columns[column_index - 1] if source_row == 1 else original.rows[source_row - 2][column_index - 1]
            if type(old) is not type(new) or old != new:
                if isinstance(old, WorkflowFormula):
                    raise WorkflowValidationError("Formula cells cannot be modified by a workflow.")
                changes[f"{get_column_letter(column_index)}{source_row}"] = new
    stream = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(stream, "w") as target:
        paths = _sheet_paths(source)
        if sheet_name is None and len(paths) == 1:
            sheet_name = next(iter(paths))
        if sheet_name not in paths:
            raise WorkflowValidationError("Select a valid worksheet.")
        sheet_path = paths[sheet_name]
        table_ranges = _table_ranges(source, paths).get(sheet_path, [])
        if table_ranges and (structural or output.structural_edits):
            raise WorkflowValidationError("Structural edits are not supported on a worksheet with tables.")
        for coordinate in changes:
            row, column = coordinate_to_tuple(coordinate)
            if any(top == row and left <= column <= right for left, top, right, _ in table_ranges):
                raise WorkflowValidationError("Changing an Excel table header is not supported.")
        sheet_names = {sheet_key(name) for name in paths}
        shared = _shared_strings(source) if "xl/sharedStrings.xml" in source.namelist() else None
        has_formulas = count_formulas(data) > 0
        edits = output.structural_edits
        if has_formulas and (structural or edits):
            if edits is None:
                raise WorkflowValidationError("Workbook structural edit history is unavailable.")
            _validate_structural_edits(original_rows, original_columns, row_ids, column_ids, edits)
        row_edits = [edit for edit in edits or [] if edit.axis == "row"]
        column_edits = [edit for edit in edits or [] if edit.axis == "column"]
        deleted_rows = sorted(set(original_rows) - set(kept_rows)) if structural else []
        deleted_row_set = set(deleted_rows)
        deleted_columns = sorted(set(range(1, len(original.columns) + 1)) - set(kept_columns)) if structural else []
        deleted_column_set = set(deleted_columns)
        rewritten = {}
        sheet_roots = {}
        sheet_ignorable = {}
        expansion_bound = sum(member.file_size for member in source.infolist())
        for current_sheet, path in paths.items():
            if path != sheet_path and shared is None and not has_formulas:
                continue
            content = source.read(path)
            sheet = ElementTree.fromstring(content)
            sheet_ignorable[current_sheet] = _sheet_ignorable_namespaces(content, sheet)
            selected_structural = structural and path == sheet_path
            if path == sheet_path and (structural or edits) and sheet.find(f"{{{_MAIN_NS}}}mergeCells") is not None:
                raise WorkflowValidationError("Structural edits are not supported on a worksheet with merged cells.")
            if path == sheet_path and changes:
                merged = set()
                for item in sheet.findall(f"{{{_MAIN_NS}}}mergeCells/{{{_MAIN_NS}}}mergeCell"):
                    left, top, right, bottom = range_boundaries(item.get("ref"))
                    merged.update((row, column) for row in range(top, bottom + 1)
                                  for column in range(left, right + 1) if (row, column) != (top, left))
                for coordinate in changes:
                    row, column = coordinate_to_tuple(coordinate)
                    if (row, column) in merged:
                        raise WorkflowValidationError("A workflow cannot change a non-anchor merged cell.")
            if selected_structural and sheet.find(f".//{{{_MAIN_NS}}}pane") is not None:
                raise WorkflowValidationError("Removing rows or columns is not supported with frozen or split panes.")
            if selected_structural and column_structural and sheet.find(f"{{{_MAIN_NS}}}cols") is not None:
                raise WorkflowValidationError("Removing columns with custom column formatting is not supported.")
            for cell in sheet.findall(f".//{{{_MAIN_NS}}}c"):
                coordinate = cell.get("r")
                if selected_structural:
                    match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", coordinate or "")
                    if not match:
                        raise WorkflowValidationError("The worksheet has invalid cell references.")
                    if int(match.group(2)) in deleted_row_set or column_index_from_string(match.group(1)) in deleted_column_set:
                        continue
                if cell.find(f"{{{_MAIN_NS}}}f") is not None:
                    if has_formulas and edits:
                        formula = cell.find(f"{{{_MAIN_NS}}}f")
                        formula.text = _adjust_formula_references(
                            formula.text, sheet_name, row_edits, column_edits,
                            current_sheet=current_sheet, sheet_names=sheet_names,
                        )
                    cached = cell.find(f"{{{_MAIN_NS}}}v")
                    if cached is not None:
                        cell.remove(cached)
                if path == sheet_path and coordinate in changes:
                    value = changes.pop(coordinate)
                elif shared is not None and cell.get("t") == "s":
                    index = cell.find(f"{{{_MAIN_NS}}}v")
                    try:
                        number = int(index.text) if index is not None and index.text is not None else -1
                        if number < 0:
                            raise ValueError()
                        value = shared[number]
                    except (ValueError, IndexError) as error:
                        raise WorkflowValidationError("Invalid shared-string reference.") from error
                else:
                    continue
                expansion_bound += _write_cell_value(cell, value)
                if expansion_bound > _MAX_UNCOMPRESSED:
                    raise WorkflowValidationError("The output workbook exceeds the supported size.")
            if path == sheet_path and changes:
                expansion_bound = _add_cell_changes(sheet, changes, expansion_bound)
                changes.clear()
            if selected_structural:
                data_element = sheet.find(f"{{{_MAIN_NS}}}sheetData")
                if data_element is None:
                    raise WorkflowValidationError("The worksheet has no data.")
                row_mapping = {1: 1, **{old: index for index, old in enumerate(row_ids, start=2) if old is not None}}
                column_mapping = {old: index for index, old in enumerate(column_ids, start=1) if old is not None}
                previous_row = 0
                for row in list(data_element):
                    if row.tag != f"{{{_MAIN_NS}}}row":
                        raise WorkflowValidationError("The worksheet contains unsupported row data.")
                    try:
                        old_row = int(row.get("r", ""))
                    except ValueError as error:
                        raise WorkflowValidationError("The worksheet has invalid row references.") from error
                    if old_row <= previous_row:
                        raise WorkflowValidationError("The worksheet has ambiguous row references.")
                    previous_row = old_row
                    if old_row not in row_mapping:
                        data_element.remove(row)
                        continue
                    new_row = row_mapping[old_row]
                    row.set("r", str(new_row))
                    if column_structural:
                        row.attrib.pop("spans", None)
                    for cell in row.findall(f"{{{_MAIN_NS}}}c"):
                        coordinate = cell.get("r", "")
                        match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", coordinate)
                        if not match or int(match.group(2)) != old_row:
                            raise WorkflowValidationError("The worksheet has invalid cell references.")
                        old_column = column_index_from_string(match.group(1))
                        if old_column not in column_mapping:
                            row.remove(cell)
                            continue
                        cell.set("r", f"{get_column_letter(column_mapping[old_column])}{new_row}")
                for index, old in enumerate(row_ids, start=2):
                    if old is None:
                        row = ElementTree.SubElement(data_element, f"{{{_MAIN_NS}}}row", {"r": str(index)})
                        ElementTree.SubElement(row, f"{{{_MAIN_NS}}}c", {"r": f"A{index}"})
                header = next((row for row in data_element if row.get("r") == "1"), None)
                if header is None:
                    raise WorkflowValidationError("The worksheet header is missing.")
                if any(cell.tag != f"{{{_MAIN_NS}}}c" or not re.fullmatch(r"[A-Z]+1", cell.get("r", ""))
                       for cell in header):
                    raise WorkflowValidationError("The worksheet contains an invalid header.")
                for index, old in enumerate(column_ids, start=1):
                    if old is None:
                        cell = ElementTree.SubElement(header, f"{{{_MAIN_NS}}}c", {"r": f"{get_column_letter(index)}1", "t": "inlineStr"})
                        inline = ElementTree.SubElement(cell, f"{{{_MAIN_NS}}}is")
                        text = ElementTree.SubElement(inline, f"{{{_MAIN_NS}}}t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
                        text.text = output.columns[index - 1]
                header[:] = sorted(header, key=lambda cell: column_index_from_string(re.match(r"([A-Z]+)", cell.get("r", "")).group(1)))
                data_element[:] = sorted(data_element, key=lambda row: int(row.get("r")))
                dimension = sheet.find(f"{{{_MAIN_NS}}}dimension")
                if dimension is not None:
                    dimension.set("ref", f"A1:{get_column_letter(len(output.columns))}{len(output.rows) + 1}")
                for view in sheet.findall(f".//{{{_MAIN_NS}}}sheetView"):
                    view.attrib.pop("topLeftCell", None)
                    for selection in view.findall(f"{{{_MAIN_NS}}}selection"):
                        selection.set("activeCell", "A1")
                        selection.set("sqref", "A1")
            if path == sheet_path and inserted_changes:
                expansion_bound = _add_cell_changes(sheet, inserted_changes, expansion_bound)
                inserted_changes.clear()
            sheet_roots[current_sheet] = sheet
        if has_formulas:
            calculate_caches(sheet_roots)
        for name, sheet in sheet_roots.items():
            if sheet_ignorable[name]:
                prefixes = []
                for index, namespace in enumerate(sheet_ignorable[name]):
                    prefix = f"fbcompat{index}"
                    sheet.set(f"xmlns:{prefix}", namespace)
                    prefixes.append(prefix)
                sheet.set(_MC_IGNORABLE, " ".join(prefixes))
            rewritten[paths[name]] = ElementTree.tostring(sheet, encoding="utf-8", xml_declaration=True)
        if changes:
            raise WorkflowValidationError("The workbook contains unsupported cell references.")
        if has_formulas:
            workbook = ElementTree.fromstring(source.read("xl/workbook.xml"))
            calculation = workbook.find(f"{{{_MAIN_NS}}}calcPr")
            if calculation is None:
                calculation = ElementTree.Element(f"{{{_MAIN_NS}}}calcPr")
                later = {"oleSize", "customWorkbookViews", "pivotCaches", "smartTagPr", "smartTagTypes",
                         "webPublishing", "fileRecoveryPr", "webPublishObjects", "extLst"}
                position = next((index for index, child in enumerate(workbook)
                                 if child.tag in {f"{{{_MAIN_NS}}}{name}" for name in later}), len(workbook))
                workbook.insert(position, calculation)
            calculation.set("calcMode", "auto")
            calculation.set("fullCalcOnLoad", "1")
            calculation.set("forceFullCalc", "1")
            rewritten["xl/workbook.xml"] = ElementTree.tostring(workbook, encoding="utf-8", xml_declaration=True)
        if shared is not None:
            rel_path = "xl/_rels/workbook.xml.rels"
            relationships = ElementTree.fromstring(source.read(rel_path))
            matches = [item for item in relationships if item.get("Type") == f"{_REL_NS}/sharedStrings"]
            if len(matches) != 1 or matches[0].get("Target") not in {"sharedStrings.xml", "/xl/sharedStrings.xml"} or matches[0].get("TargetMode"):
                raise WorkflowValidationError("Invalid shared-string relationship.")
            relationships.remove(matches[0])
            rewritten[rel_path] = ElementTree.tostring(relationships, encoding="utf-8", xml_declaration=True)
            content_types = ElementTree.fromstring(source.read("[Content_Types].xml"))
            overrides = [item for item in content_types.findall(f"{{{_CONTENT_NS}}}Override") if item.get("PartName") == "/xl/sharedStrings.xml"]
            if len(overrides) != 1:
                raise WorkflowValidationError("Invalid shared-string content type.")
            content_types.remove(overrides[0])
            rewritten["[Content_Types].xml"] = ElementTree.tostring(content_types, encoding="utf-8", xml_declaration=True)
        total_size = 0
        for member in source.infolist():
            if shared is not None and member.filename == "xl/sharedStrings.xml":
                continue
            contents = rewritten.get(member.filename)
            if contents is None:
                contents = source.read(member.filename)
            total_size += len(contents)
            if total_size > _MAX_UNCOMPRESSED:
                raise WorkflowValidationError("The output workbook exceeds the supported size.")
            target.writestr(member, contents)
    return stream.getvalue()
