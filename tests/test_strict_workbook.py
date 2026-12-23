import io
import zipfile
from datetime import datetime
from xml.etree import ElementTree

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.worksheet.table import Table, TableStyleInfo

from fbroom import strict_workbook, strict_workflow


def workbook_bytes(formula=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "Customers"
    sheet.append(["name", "id"])
    sheet.append([" Alice ", "=1+1" if formula else "001"])
    sheet["A2"].font = Font(bold=True, color="FFFF0000")
    sheet.column_dimensions["A"].width = 28
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


def excel_metadata_workbook(raw):
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(output, "w") as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                contents = contents.replace(
                    b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
                    b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                    b' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
                    b' xmlns:x14ac="http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac"'
                    b' xmlns:xr="http://schemas.microsoft.com/office/spreadsheetml/2014/revision"'
                    b' xmlns:xr2="http://schemas.microsoft.com/office/spreadsheetml/2015/revision2"'
                    b' xmlns:xr3="http://schemas.microsoft.com/office/spreadsheetml/2016/revision3"'
                    b' mc:Ignorable="x14ac xr xr2 xr3"'
                    b' xr:uid="{7E49C11F-2685-4C13-839A-7C2BFD374CE1}">',
                )
                contents = contents.replace(b'<sheetFormatPr ', b'<sheetFormatPr x14ac:dyDescent="0.35" ', 1)
                contents = contents.replace(b'<row r="2"', b'<row x14ac:dyDescent="0.35" r="2"', 1)
            target.writestr(item, contents)
    return output.getvalue()


def test_excel_compatibility_metadata_survives_workbook_edits():
    raw = excel_metadata_workbook(workbook_bytes())
    assert strict_workbook.list_sheets(raw) == ["Customers"]
    original = strict_workbook.read_xlsx(raw)
    output, _ = strict_workflow.apply_steps(original, [
        {"action": "normalize", "column": "name", "params": {"case": "upper"}},
    ])
    result = strict_workbook.write_xlsx(raw, original, output)
    assert strict_workbook.read_xlsx(result).rows == [["ALICE", "001"]]
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        sheet = archive.read("xl/worksheets/sheet1.xml")
        namespaces = dict(value for _, value in ElementTree.iterparse(io.BytesIO(sheet), events=("start-ns",)))
        root = ElementTree.fromstring(sheet)
        ignorable = root.get("{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable")
        assert {namespaces[prefix] for prefix in ignorable.split()} == {
            "http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac",
            "http://schemas.microsoft.com/office/spreadsheetml/2014/revision",
            "http://schemas.microsoft.com/office/spreadsheetml/2015/revision2",
            "http://schemas.microsoft.com/office/spreadsheetml/2016/revision3",
        }
        assert root.get("{http://schemas.microsoft.com/office/spreadsheetml/2014/revision}uid")
        row = root.find(f".//{{{strict_workbook._MAIN_NS}}}row[@r='2']")
        assert row.get("{http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac}dyDescent") == "0.35"


@pytest.mark.parametrize(("before", "after"), [
    (b'x14ac:dyDescent="0.35"', b'x14ac:unsupported="0.35"'),
    (b'mc:Ignorable="x14ac xr xr2 xr3"', b'mc:Ignorable="x14ac xr missing"'),
    (b'mc:Ignorable="x14ac xr xr2 xr3"', b'mc:Ignorable="xr xr2 xr3"'),
    (b'xmlns:xr3="http://schemas.microsoft.com/office/spreadsheetml/2016/revision3"',
     b'xmlns:xr3="https://example.invalid/unsupported"'),
])
def test_excel_compatibility_rejects_unsupported_attributes_and_namespaces(before, after):
    raw = excel_metadata_workbook(workbook_bytes())
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(result, "w") as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                assert before in contents
                contents = contents.replace(before, after, 1)
            target.writestr(item, contents)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="unsupported"):
        strict_workbook.read_xlsx(result.getvalue())


def test_workbook_text_changes_preserve_styles_sheet_and_original():
    raw = workbook_bytes()
    original = strict_workbook.read_xlsx(raw)
    steps = [
        {"action": "normalize", "column": "name", "params": {"case": "upper"}},
        {"action": "rename", "column": "id", "params": {"new_name": "number"}},
    ]
    strict_workbook.validate_xlsx_steps(steps)
    output, _ = strict_workflow.apply_steps(original, steps)
    result = strict_workbook.write_xlsx(raw, original, output)
    with zipfile.ZipFile(io.BytesIO(raw)) as before, zipfile.ZipFile(io.BytesIO(result)) as after:
        for name in before.namelist():
            if name != "xl/worksheets/sheet1.xml":
                assert before.read(name) == after.read(name)
    book = load_workbook(io.BytesIO(result))
    sheet = book["Customers"]
    assert sheet["A2"].value == "ALICE"
    assert sheet["B1"].value == "number"
    assert sheet["B2"].value == "001"
    assert sheet["A2"].font.bold and sheet["A2"].font.color.rgb == "FFFF0000"
    assert sheet.column_dimensions["A"].width == 28
    book.close()
    assert strict_workbook.read_xlsx(raw).rows == [[" Alice ", "001"]]


def test_merged_cells_are_preserved_for_nonstructural_edits_and_reject_structural_edits():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "note"])
    sheet.append([" Alice ", None])
    sheet.merge_cells("A2:B2")
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    original = strict_workbook.read_xlsx(raw)
    normalized, _ = strict_workflow.apply_steps(original, [
        {"action": "normalize", "column": "name", "params": {"case": "upper"}},
    ])
    output = strict_workbook.write_xlsx(raw, original, normalized)
    restored = load_workbook(io.BytesIO(output))
    assert str(restored.active.merged_cells) == "A2:B2"
    assert restored.active["A2"].value == "ALICE"
    restored.close()
    structural, _ = strict_workflow.apply_steps(original, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="merged cells"):
        strict_workbook.write_xlsx(raw, original, structural)


def test_excel_table_preserved_for_cell_edits_but_not_header_or_structural_changes():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "id"])
    sheet.append([" Alice ", "001"])
    table = Table(displayName="Customers", ref="A1:B2")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    sheet.add_table(table)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    original = strict_workbook.read_xlsx(raw)
    normalized, _ = strict_workflow.apply_steps(original, [
        {"action": "normalize", "column": "name", "params": {"case": "upper"}},
    ])
    result = strict_workbook.write_xlsx(raw, original, normalized)
    restored = load_workbook(io.BytesIO(result))
    assert restored.active.tables["Customers"].ref == "A1:B2"
    assert restored.active["A2"].value == "ALICE"
    assert restored.active.tables["Customers"].tableStyleInfo.name == "TableStyleMedium2"
    restored.close()
    renamed, _ = strict_workflow.apply_steps(original, [
        {"action": "rename", "column": "name", "params": {"new_name": "person"}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="table header"):
        strict_workbook.write_xlsx(raw, original, renamed)
    structural, _ = strict_workflow.apply_steps(original, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="tables"):
        strict_workbook.write_xlsx(raw, original, structural)


def test_structural_edit_on_another_sheet_preserves_excel_table():
    book = Workbook()
    book.active.title = "Data"
    book.active.append(["name"])
    book.active.append(["Alice"])
    other = book.create_sheet("Lookup")
    other.append(["id", "value"])
    other.append(["1", "Example"])
    other.add_table(Table(displayName="LookupTable", ref="A1:B2"))
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    original = strict_workbook.read_xlsx(raw, "Data")
    changed, _ = strict_workflow.apply_steps(original, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
    ])
    output = strict_workbook.write_xlsx(raw, original, changed, "Data")
    restored = load_workbook(io.BytesIO(output))
    assert restored["Data"]["A3"].value == "Alice"
    assert restored["Lookup"].tables["LookupTable"].ref == "A1:B2"
    assert restored["Lookup"]["B2"].value == "Example"
    restored.close()


@pytest.mark.parametrize(("part", "before", "after"), [
    ("xl/worksheets/_rels/sheet1.xml.rels", b'Target="/xl/tables/table1.xml"', b'Target="https://example.invalid/table" TargetMode="External"'),
    ("xl/tables/table1.xml", b'name="name"', b'name="different"'),
    ("xl/tables/table1.xml", b'<tableColumn id="1"', b'<tableColumn totalsRowFunction="sum" id="1"'),
])
def test_excel_tables_reject_unsafe_relationships_and_inconsistent_metadata(part, before, after):
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["Alice", "1"])
    book.active.add_table(Table(displayName="Customers", ref="A1:B2"))
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    altered = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as source, zipfile.ZipFile(altered, "w") as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == part:
                assert before in contents
                contents = contents.replace(before, after, 1)
            target.writestr(item, contents)
    with pytest.raises(strict_workflow.WorkflowValidationError):
        strict_workbook.read_xlsx(altered.getvalue())


@pytest.mark.parametrize("merge_xml", [
    b'<mergeCells count="1"><mergeCell ref="A2:Z100001"/></mergeCells>',
    b'<mergeCells count="2"><mergeCell ref="A2:B2"/><mergeCell ref="B2:B3"/></mergeCells>',
    b'<mergeCells count="1"><mergeCell ref="A3:A2"/></mergeCells>',
])
def test_invalid_or_excessive_merged_ranges_are_rejected(merge_xml):
    stream = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook_bytes())) as source, zipfile.ZipFile(stream, "w") as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                contents = contents.replace(b"</worksheet>", merge_xml + b"</worksheet>")
            target.writestr(item, contents)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="merged cells"):
        strict_workbook.read_xlsx(stream.getvalue())


def test_workbook_rejects_complex_features_and_structural_steps():
    with pytest.raises(strict_workflow.WorkflowValidationError):
        strict_workbook.validate_xlsx_steps([{"action": "unsupported"}])
    stream = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook_bytes())) as source, zipfile.ZipFile(stream, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        target.writestr("xl/drawings/drawing1.xml", "<drawing/>")
    with pytest.raises(strict_workflow.WorkflowValidationError):
        strict_workbook.read_xlsx(stream.getvalue())


def test_formulas_are_preserved_with_local_cached_results_and_cannot_be_modified():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "total"])
    sheet.append([" Alice ", "=1+1"])
    other = book.create_sheet("Other")
    other["A1"] = "='Sheet'!B2"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    cached = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as archive, zipfile.ZipFile(cached, "w") as target:
        for item in archive.infolist():
            contents = archive.read(item.filename)
            if item.filename.startswith("xl/worksheets/"):
                root = ElementTree.fromstring(contents)
                for cell in root.findall(f".//{{{strict_workbook._MAIN_NS}}}c"):
                    if cell.find(f"{{{strict_workbook._MAIN_NS}}}f") is not None:
                        cell.find(f"{{{strict_workbook._MAIN_NS}}}v").text = "123"
                contents = ElementTree.tostring(root)
            target.writestr(item, contents)
    raw = cached.getvalue()
    assert strict_workbook.quality_formula_values(raw, "Sheet") == {(2, 2): 2}
    assert strict_workbook.quality_formula_values(raw, "Other") == {(1, 1): 2}
    source = strict_workbook.read_xlsx(raw, "Sheet")
    assert strict_workbook.count_formulas(raw) == 2
    strict_workbook.validate_xlsx_steps([{"action": "deduplicate"}], raw)
    result, _ = strict_workflow.apply_steps(source, [
        {"action": "normalize", "column": "name", "params": {"case": "lower"}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="requires text"):
        strict_workflow.apply_steps(source, [
            {"action": "normalize", "column": "total", "params": {"case": "upper"}},
        ])
    output = strict_workbook.write_xlsx(raw, source, result, "Sheet")
    restored = load_workbook(io.BytesIO(output), data_only=False)
    assert restored["Sheet"]["B2"].value == "=1+1"
    assert restored["Other"]["A1"].value == "='Sheet'!B2"
    assert restored.calculation.fullCalcOnLoad and restored.calculation.forceFullCalc
    restored.close()
    values = load_workbook(io.BytesIO(output), data_only=True)
    assert values["Sheet"]["B2"].value == 2
    assert values["Other"]["A1"].value == 2
    values.close()
    assert strict_workbook.formula_cache_details(output, "Sheet") == (2, 2, {(2, 2): 2}, [])


def test_multisheet_structural_edits_adjust_only_references_to_selected_sheet():
    book = Workbook()
    data = book.active
    data.title = "Data"
    data.append(["name", "value", "total"])
    data.append(["A", 10, "=SUM(B3:B4)+'Other Sheet'!B2"])
    data.append(["B", 20, None])
    data.append(["C", 30, None])
    other = book.create_sheet("Other Sheet")
    other.append(["formula", "number", "local"])
    other.append(["=SUM('Data'!B3:B4)+C2", 7, 4])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw, "Data")
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 3}},
        {"action": "insert_column", "column": None, "params": {"position": 2, "new_name": "blank"}},
    ])
    result = strict_workbook.write_xlsx(raw, source, output, "Data")
    restored = load_workbook(io.BytesIO(result))
    assert restored["Data"]["D2"].value == "=SUM(C4:C5)+'Other Sheet'!B2"
    assert restored["Other Sheet"]["A2"].value == "=SUM('Data'!C4:C5)+C2"
    assert restored["Other Sheet"]["B2"].value == 7
    restored.close()
    values = load_workbook(io.BytesIO(result), data_only=True)
    assert values["Data"]["D2"].value == 57
    assert values["Other Sheet"]["A2"].value == 54
    values.close()


def test_multisheet_structural_edit_rejects_unsafe_other_sheet_formula():
    book = Workbook()
    book.active.append(["name", "value"])
    book.active.append(["A", 1])
    other = book.create_sheet("Other")
    other["A1"] = '=INDIRECT("Sheet!B2")'
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw, "Sheet")
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="function"):
        strict_workbook.write_xlsx(raw, source, output, "Sheet")


def test_workbook_rejects_noncanonical_other_sheet_cell_references():
    book = Workbook()
    book.active.append(["name", "value"])
    book.active.append(["A", "=Other!A1"])
    book.create_sheet("Other")["A1"] = 5
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    altered = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as archive, zipfile.ZipFile(altered, "w") as target:
        for item in archive.infolist():
            contents = archive.read(item.filename)
            if item.filename == "xl/worksheets/sheet2.xml":
                contents = contents.replace(b'r="A1"', b'r="a1"')
            target.writestr(item, contents)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="invalid cell references"):
        strict_workbook.read_xlsx(altered.getvalue(), "Sheet")


def test_workbook_rejects_casefold_ambiguous_sheet_names():
    book = Workbook()
    book.active.title = "Straße"
    book.active.append(["name"])
    book.create_sheet("STRASSE")["A1"] = "value"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    with pytest.raises(strict_workflow.WorkflowValidationError, match="ambiguous worksheet names"):
        strict_workbook.read_xlsx(stream.getvalue(), "Straße")


def test_unicode_sheet_names_do_not_match_different_names_by_casefold():
    book = Workbook()
    book.active.title = "Straße"
    book.active.append(["name", "value"])
    book.active.append(["A", 5])
    book.create_sheet("Summary")["A1"] = "=STRASSE!B2"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw, "Straße")
    result = strict_workbook.write_xlsx(raw, source, source, "Straße")
    assert strict_workbook.formula_cache_details(result, "Straße")[1] == 0
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="unsupported worksheet reference"):
        strict_workbook.write_xlsx(raw, source, output, "Straße")


def test_multisheet_deletion_updates_ranges_and_rejects_deleted_cell_references():
    book = Workbook()
    book.active.append(["name", "value"])
    book.active.append(["A", 1])
    book.active.append(["B", 2])
    book.active.append(["C", 3])
    other = book.create_sheet("Summary")
    other["A1"] = "=SUM(Sheet!B2:B4)"
    other["A2"] = "=Sheet!B3"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw, "Sheet")
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "delete_row", "column": None, "params": {"row": 3}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="would remove"):
        strict_workbook.write_xlsx(raw, source, output, "Sheet")
    book = load_workbook(io.BytesIO(raw))
    book["Summary"]["A2"] = "=Sheet!B4"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw, "Sheet")
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "delete_row", "column": None, "params": {"row": 3}},
    ])
    result = strict_workbook.write_xlsx(raw, source, output, "Sheet")
    formulas = load_workbook(io.BytesIO(result))
    assert formulas["Summary"]["A1"].value == "=SUM(Sheet!B2:B3)"
    assert formulas["Summary"]["A2"].value == "=Sheet!B3"
    formulas.close()
    values = load_workbook(io.BytesIO(result), data_only=True)
    assert values["Summary"]["A1"].value == 4
    assert values["Summary"]["A2"].value == 3
    values.close()


def test_formula_calculation_limits_and_uncalculated_caches():
    book = Workbook()
    sheet = book.active
    sheet.append(["number", "sum", "dependent", "fraction", "unsupported", "cycle", "overflow", "huge"])
    sheet.append([5, "=SUM(A2:A3)+3", "=B2*2", "=1/2", "=IF(A2>0,1,0)", "=F2+1", "=999999999999999+1", "=1E999999999"])
    sheet.append(["ignored", None, None, None, None, None, None, None])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    cached = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as archive, zipfile.ZipFile(cached, "w") as target:
        for item in archive.infolist():
            contents = archive.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = ElementTree.fromstring(contents)
                for cell in root.findall(f".//{{{strict_workbook._MAIN_NS}}}c"):
                    if cell.find(f"{{{strict_workbook._MAIN_NS}}}f") is not None:
                        cell.find(f"{{{strict_workbook._MAIN_NS}}}v").text = "123"
                contents = ElementTree.tostring(root)
            target.writestr(item, contents)
    raw = cached.getvalue()
    source = strict_workbook.read_xlsx(raw)
    result = strict_workbook.write_xlsx(raw, source, source)
    assert strict_workbook.formula_cache_details(result) == (
        7, 2, {(2, 2): 8, (2, 3): 16},
        [{"sheet": "Sheet", "cell": f"{column}2"} for column in "DEFGH"],
    )
    values = load_workbook(io.BytesIO(result), data_only=True)
    assert list(values.active.values)[1] == (5, 8, 16, None, None, None, None, None)
    values.close()


def test_local_min_max_average_skip_non_numeric_range_cells():
    book = Workbook()
    sheet = book.active
    sheet.append(["data", "min", "max", "average", "fraction", "empty-average"])
    sheet.append([2, "=MIN(A2:A5)", "=MAX(A2:A5,10)", "=AVERAGE(A2:A5)",
                  "=AVERAGE(A2:A3,2)", "=AVERAGE(A4:A5)"])
    sheet.append([4])
    sheet.append(["ignored"])
    sheet.append([None])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    table = strict_workbook.read_xlsx(raw)
    result = strict_workbook.write_xlsx(raw, table, table)
    values = load_workbook(io.BytesIO(result), data_only=True)
    assert tuple(values.active.values)[1][1:] == (2, 10, 3, None, None)
    values.close()
    total, calculated, _, uncalculated = strict_workbook.formula_cache_details(result)
    assert (total, calculated) == (5, 3)
    assert uncalculated == [{"sheet": "Sheet", "cell": "E2"}, {"sheet": "Sheet", "cell": "F2"}]


def test_deduplicate_simple_workbook_moves_surviving_rows_and_styles():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "id"])
    sheet.append([" Alice ", "001"])
    sheet.append(["alice", "001"])
    sheet.append(["BOB", "002"])
    sheet["A4"].font = Font(bold=True)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    steps = [
        {"action": "normalize", "column": "name", "params": {"case": "lower"}},
        {"action": "deduplicate", "column": None, "params": {}},
    ]
    strict_workbook.validate_xlsx_steps(steps, raw)
    source = strict_workbook.read_xlsx(raw)
    result, _ = strict_workflow.apply_steps(source, steps)
    output = strict_workbook.write_xlsx(raw, source, result)
    restored = load_workbook(io.BytesIO(output))
    assert list(restored.active.values) == [("name", "id"), ("alice", "001"), ("bob", "002")]
    assert restored.active["A3"].font.bold
    restored.close()


def test_remove_workbook_columns_moves_cells_and_rejects_unsafe_layouts():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "remove", "id"])
    sheet.append([" Alice ", "secret", 42])
    sheet["C2"].font = Font(bold=True)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    steps = [
        {"action": "drop_column", "column": "remove", "params": {}},
        {"action": "normalize", "column": "name", "params": {"case": "lower"}},
    ]
    strict_workbook.validate_xlsx_steps(steps, raw)
    source = strict_workbook.read_xlsx(raw)
    result, _ = strict_workflow.apply_steps(source, steps)
    output = strict_workbook.write_xlsx(raw, source, result)
    restored = load_workbook(io.BytesIO(output))
    assert list(restored.active.values) == [("name", "id"), ("alice", 42)]
    assert restored.active["B2"].font.bold
    restored.close()
    book = load_workbook(io.BytesIO(raw))
    book.active["A2"] = "=SUM(B2:C2)"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source = strict_workbook.read_xlsx(stream.getvalue())
    result, _ = strict_workflow.apply_steps(source, [{"action": "drop_column", "column": "remove", "params": {}}])
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(stream.getvalue(), source, result)))
    assert restored.active["A2"].value == "=SUM(B2:B2)"
    restored.close()
    with pytest.raises(strict_workflow.WorkflowValidationError, match="would remove"):
        strict_workbook._adjust_formula_references(
            "B2", "Sheet", [], [strict_workflow.WorkflowStructuralEdit("column", "delete", (2,))],
        )


def test_insert_blank_rows_and_columns_without_formulas():
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["Alice", 1])
    book.active.append(["Bob", 2])
    book.active["B3"].font = Font(bold=True)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    steps = [
        {"action": "insert_column", "column": None, "params": {"position": 2, "new_name": "note"}},
        {"action": "insert_row", "column": None, "params": {"row": 3}},
        {"action": "insert_row", "column": None, "params": {"row": 5}},
    ]
    source = strict_workbook.read_xlsx(raw)
    result, _ = strict_workflow.apply_steps(source, steps)
    output = strict_workbook.write_xlsx(raw, source, result)
    restored = load_workbook(io.BytesIO(output))
    assert list(restored.active.values) == [
        ("name", "note", "id"), ("Alice", None, 1),
        (None, None, None), ("Bob", None, 2), (None, None, None),
    ]
    assert restored.active["C4"].font.bold
    restored.close()


def test_insertions_update_formula_cells_ranges_and_outside_references():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "amount", "total"])
    sheet.append(["A", 10, "=SUM($B$2:B4)+D9"])
    sheet.append(["B", 20, "=$B3"])
    sheet.append(["C", 30, "=B4"])
    sheet["C3"].font = Font(bold=True)
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_column", "column": None, "params": {"position": 2, "new_name": "note"}},
        {"action": "insert_row", "column": None, "params": {"row": 3}},
    ])
    result = strict_workbook.write_xlsx(raw, source, output)
    restored = load_workbook(io.BytesIO(result))
    assert restored.active["D2"].value == "=SUM($C$2:C5)+E10"
    assert restored.active["D4"].value == "=$C4" and restored.active["D4"].font.bold
    assert restored.active["D5"].value == "=C5"
    restored.close()


def test_formula_ranges_follow_order_of_insertion_and_deletion():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "value", "total"])
    sheet.append(["A", 1, None])
    sheet.append(["B", 2, "=SUM(B2:B3)"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source = strict_workbook.read_xlsx(stream.getvalue())
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 3}},
        {"action": "delete_row", "column": None, "params": {"row": 2}},
    ])
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(stream.getvalue(), source, output)))
    assert restored.active["C3"].value == "=SUM(B2:B3)"
    restored.close()


def test_column_ranges_follow_order_of_insertion_and_deletion():
    book = Workbook()
    sheet = book.active
    sheet.append(["formula", "remove", "keep"])
    sheet.append(["=SUM(B2:C2)", 1, 2])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source = strict_workbook.read_xlsx(stream.getvalue())
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_column", "column": None, "params": {"position": 3, "new_name": "blank"}},
        {"action": "drop_column", "column": "remove", "params": {}},
    ])
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(stream.getvalue(), source, output)))
    assert restored.active["A2"].value == "=SUM(B2:C2)"
    restored.close()


def test_insertions_and_deletions_reject_unsafe_formula_references():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "value", "total"])
    sheet.append(["A", 1, "=B3"])
    sheet.append(["B", 2, None])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source = strict_workbook.read_xlsx(stream.getvalue())
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 3}},
        {"action": "delete_row", "column": None, "params": {"row": 4}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="would remove"):
        strict_workbook.write_xlsx(stream.getvalue(), source, output)
    with pytest.raises(strict_workflow.WorkflowValidationError, match="worksheet limits"):
        strict_workbook._adjust_formula_references(
            "XFD1048576", "Sheet", [strict_workflow.WorkflowStructuralEdit("row", "insert", (2,))], [],
        )
    with pytest.raises(strict_workflow.WorkflowValidationError, match="worksheet limits"):
        strict_workbook._adjust_formula_references(
            "XFD1", "Sheet", [], [strict_workflow.WorkflowStructuralEdit("column", "insert", (1,))],
        )


def test_formula_rewrites_preserve_literals_and_support_common_functions():
    result = strict_workbook._adjust_formula_references(
        'IF(COUNTIF(B2:B3,"B2")>0,LEFT(C3,2),SUMIF(B2:B3,">0",C2:C3))',
        "Sheet", [strict_workflow.WorkflowStructuralEdit("row", "insert", (3,))],
        [strict_workflow.WorkflowStructuralEdit("column", "insert", (2,))],
    )
    assert result == 'IF(COUNTIF(C2:C4,"B2")>0,LEFT(D4,2),SUMIF(C2:C4,">0",D2:D4))'


@pytest.mark.parametrize(("position", "expected"), [
    (2, "SUM(A3:A5)"),
    (3, "SUM(A2:A5)"),
    (5, "SUM(A2:A4)"),
])
def test_row_insertion_handles_range_boundaries(position, expected):
    edit = strict_workflow.WorkflowStructuralEdit("row", "insert", (position,))
    assert strict_workbook._adjust_formula_references("SUM(A2:A4)", "Sheet", [edit], []) == expected


def test_no_net_structural_change_still_checks_formula_references():
    book = Workbook()
    book.active.append(["name", "formula"])
    book.active.append(["A", "=A1048576"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source = strict_workbook.read_xlsx(stream.getvalue())
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
        {"action": "delete_row", "column": None, "params": {"row": 2}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="worksheet limits"):
        strict_workbook.write_xlsx(stream.getvalue(), source, output)


def test_formula_reference_rewrite_requires_consistent_edit_history():
    raw = workbook_bytes(formula=True)
    source = strict_workbook.read_xlsx(raw)
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_row", "column": None, "params": {"row": 2}},
    ])
    output.structural_edits = []
    with pytest.raises(strict_workflow.WorkflowValidationError, match="does not match"):
        strict_workbook.write_xlsx(raw, source, output)


def test_insert_and_remove_with_unchanged_dimensions_still_updates_workbook():
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["Alice", 1])
    book.active.append(["Bob", 2])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    source = strict_workbook.read_xlsx(stream.getvalue())
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "insert_column", "column": None, "params": {"position": 2, "new_name": "note"}},
        {"action": "drop_column", "column": "id", "params": {}},
        {"action": "insert_row", "column": None, "params": {"row": 3}},
        {"action": "delete_row", "column": None, "params": {"row": 4}},
    ])
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(stream.getvalue(), source, output)))
    assert list(restored.active.values) == [("name", "note"), ("Alice", None), (None, None)]
    restored.close()


def test_deduplicate_rejects_frozen_panes_when_rows_would_move():
    book = Workbook()
    book.active.append(["name"])
    book.active.append(["same"])
    book.active.append(["same"])
    book.active.freeze_panes = "A2"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    result, _ = strict_workflow.apply_steps(source, [{"action": "deduplicate", "column": None, "params": {}}])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="frozen"):
        strict_workbook.write_xlsx(raw, source, result)


def test_deduplicate_adjusts_simple_formula_references_and_rejects_dynamic_formulas():
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "value", "formula"])
    sheet.append(["same", 1, "=SUM($B$2:B4)"])
    sheet.append(["same", 2, "=B3"])
    sheet.append(["other", 3, "=B4+B2"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    steps = [{"action": "deduplicate", "column": "name", "params": {}}]
    strict_workbook.validate_xlsx_steps(steps, raw)
    source = strict_workbook.read_xlsx(raw)
    result, _ = strict_workflow.apply_steps(source, steps)
    output = strict_workbook.write_xlsx(raw, source, result)
    restored = load_workbook(io.BytesIO(output))
    assert restored.active["C2"].value == "=SUM($B$2:B3)"
    assert restored.active["C3"].value == "=B3+B2"
    restored.close()
    with pytest.raises(strict_workflow.WorkflowValidationError, match="function"):
        strict_workbook._adjust_formula_references('INDIRECT("B4")', "Sheet", [], [])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="reference"):
        strict_workbook._adjust_formula_references("SUM(A:A)", "Sheet", [], [])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="would remove"):
        strict_workbook._adjust_formula_references(
            "B3+B4", "Sheet", [strict_workflow.WorkflowStructuralEdit("row", "delete", (3,))], [],
        )


def test_formula_recalculation_settings_precede_later_workbook_elements():
    stream = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook_bytes(formula=True))) as source, zipfile.ZipFile(stream, "w") as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == "xl/workbook.xml":
                root = ElementTree.fromstring(contents)
                root.remove(root.find(f"{{{strict_workbook._MAIN_NS}}}calcPr"))
                ElementTree.SubElement(root, f"{{{strict_workbook._MAIN_NS}}}webPublishing")
                contents = ElementTree.tostring(root)
            target.writestr(item, contents)
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    output = strict_workbook.write_xlsx(raw, source, source)
    with zipfile.ZipFile(io.BytesIO(output)) as archive:
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        tags = [element.tag for element in workbook]
        assert tags.index(f"{{{strict_workbook._MAIN_NS}}}calcPr") < tags.index(f"{{{strict_workbook._MAIN_NS}}}webPublishing")


def test_workbook_rejects_invalid_shared_strings():
    stream = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(workbook_bytes())) as source, zipfile.ZipFile(stream, "w") as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        target.writestr("xl/sharedStrings.xml", "<sst/>")
    with pytest.raises(strict_workflow.WorkflowValidationError):
        strict_workbook.read_xlsx(stream.getvalue())


def test_shared_strings_are_inlined_without_retaining_unused_values():
    raw = workbook_bytes()
    stream = io.BytesIO()
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    type_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(stream, "w") as target:
        for item in source.infolist():
            contents = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = ElementTree.fromstring(contents)
                cell = next(cell for cell in root.iter(f"{{{main_ns}}}c") if cell.get("r") == "A2")
                cell.clear()
                cell.set("r", "A2")
                cell.set("t", "s")
                ElementTree.SubElement(cell, f"{{{main_ns}}}v").text = "0"
                contents = ElementTree.tostring(root)
            elif item.filename == "xl/_rels/workbook.xml.rels":
                root = ElementTree.fromstring(contents)
                ElementTree.SubElement(root, f"{{{rel_ns}}}Relationship", {
                    "Id": "rId99", "Type": f"{strict_workbook._REL_NS}/sharedStrings", "Target": "sharedStrings.xml",
                })
                contents = ElementTree.tostring(root)
            elif item.filename == "[Content_Types].xml":
                root = ElementTree.fromstring(contents)
                ElementTree.SubElement(root, f"{{{type_ns}}}Override", {
                    "PartName": "/xl/sharedStrings.xml",
                    "ContentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
                })
                contents = ElementTree.tostring(root)
            target.writestr(item, contents)
        target.writestr("xl/sharedStrings.xml", f'<sst xmlns="{main_ns}"><si><t> Alice </t></si><si><t>unused secret</t></si></sst>')
    raw = stream.getvalue()
    table = strict_workbook.read_xlsx(raw)
    result, _ = strict_workflow.apply_steps(table, [
        {"action": "normalize", "column": "name", "params": {"case": "lower"}},
    ])
    output = strict_workbook.write_xlsx(raw, table, result)
    with zipfile.ZipFile(io.BytesIO(output)) as archive:
        assert "xl/sharedStrings.xml" not in archive.namelist()
        assert all(b"unused secret" not in archive.read(name) for name in archive.namelist())
    book = load_workbook(io.BytesIO(output))
    assert book.active["A2"].value == "alice"
    book.close()


def test_workbook_output_does_not_convert_text_to_formula():
    raw = workbook_bytes()
    source = strict_workbook.read_xlsx(raw)
    output = strict_workflow.WorkflowTable(source.columns, [["=1+1", "001"]])
    result = strict_workbook.write_xlsx(raw, source, output)
    book = load_workbook(io.BytesIO(result), data_only=False)
    assert book.active["A2"].value == "=1+1"
    assert book.active["A2"].data_type == "s"
    book.close()


def test_source_actions_keep_workbook_structure_formulas_and_native_types():
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["id", "amount", "status", "flag", "day", "formula"])
    sheet.append(["A-1", "10", "new", "yes", "2025-01-02", "=1+1"])
    sheet.append(["A-2", None, "old", "no", "2025-01-03", "=2+2"])
    sheet.append(["A-3", "20", "new", "yes", "2025-01-04", "=3+3"])
    sheet["B3"].font = Font(bold=True)
    sheet.add_table(Table(displayName="DataTable", ref="A1:F4"))
    book.create_sheet("Other")["A1"] = "untouched"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw, "Data")
    steps = [
        {"action": "regex_replace", "column": "id", "params": {"pattern": "^A-", "replace": ""}},
        {"action": "map", "column": "status", "params": {"mapping": {"new": "open"}}},
        {"action": "impute", "column": "amount", "params": {"strategy": "mean"}},
        {"action": "cast", "column": "amount", "params": {"to": "float"}},
        {"action": "cast", "column": "flag", "params": {"to": "bool"}},
        {"action": "cast", "column": "day", "params": {"to": "date", "fmt": "%Y-%m-%d"}},
        {"action": "conditional", "column": "status", "params": {
            "condition": {"column": "amount", "op": ">=", "value": 15}, "value": "review"}},
    ]
    strict_workbook.validate_xlsx_steps(steps, raw)
    transformed, _ = strict_workflow.apply_steps(source, steps)
    result = strict_workbook.write_xlsx(raw, source, transformed, "Data")
    restored = load_workbook(io.BytesIO(result), data_only=False)
    sheet = restored["Data"]
    assert [sheet.cell(3, col).value for col in range(1, 5)] == ["2", 15, "review", False]
    assert sheet["E2"].value == datetime(2025, 1, 2).date()
    assert sheet["B3"].font.bold and sheet["F2"].value == "=1+1"
    assert sheet.tables["DataTable"].ref == "A1:F4"
    assert restored["Other"]["A1"].value == "untouched"
    restored.close()
    assert strict_workbook.read_xlsx(result, "Data").rows[1][1] == 15


def test_workbook_fills_absent_cells_and_keeps_formula_looking_values_as_text():
    book = Workbook()
    sheet = book.active
    sheet.append(["value", "other"])
    sheet.append(["x", 1])
    sheet.append([None, 2])
    sheet.append([None, 3])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "impute", "column": "value", "params": {"strategy": "constant", "value": "=1+1"}},
    ])
    result = strict_workbook.write_xlsx(raw, source, output)
    restored = load_workbook(io.BytesIO(result))
    assert restored.active["A3"].value == "=1+1" and restored.active["A3"].data_type == "s"
    assert restored.active["A4"].value == "=1+1" and restored.active["A4"].data_type == "s"
    restored.close()


def test_workbook_source_actions_reject_formulas_unsafe_values_and_merged_followers():
    raw = workbook_bytes(formula=True)
    source = strict_workbook.read_xlsx(raw)
    for action in [
        {"action": "cast", "column": "id", "params": {"to": "int"}},
        {"action": "conditional", "column": "name", "params": {
            "condition": {"column": "id", "op": "==", "value": 2}, "value": "x"}},
        {"action": "impute", "column": "name", "params": {"strategy": "from_column", "source": "id"}},
    ]:
        with pytest.raises(strict_workflow.WorkflowValidationError, match="formula cells"):
            strict_workflow.apply_steps(source, [action])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="15-digit"):
        strict_workflow.apply_steps(strict_workflow.WorkflowTable(["n"], [["1234567890123456"]],
            row_ids=[2], column_ids=[1]), [{"action": "cast", "column": "n", "params": {"to": "int"}}])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="represented safely"):
        strict_workflow.apply_steps(strict_workflow.WorkflowTable(["n"], [["100000000000001000000"]],
            row_ids=[2], column_ids=[1]), [{"action": "cast", "column": "n", "params": {"to": "int"}}])
    book = Workbook()
    sheet = book.active
    sheet.append(["name", "note"])
    sheet.append(["x", None])
    sheet.merge_cells("A2:B2")
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "impute", "column": "note", "params": {"strategy": "constant", "value": "blocked"}},
    ])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="non-anchor merged"):
        strict_workbook.write_xlsx(raw, source, output)


def test_workbook_grouped_mean_and_mode_use_native_values_and_excel_precision():
    book = Workbook()
    sheet = book.active
    sheet.append(["group", "amount", "mode"])
    sheet.append(["a", 1, 7])
    sheet.append(["a", 2, 8])
    sheet.append(["a", 2, 7])
    sheet.append(["a", None, None])
    sheet.append(["b", 9, 4])
    sheet.append(["b", None, None])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "impute", "column": "amount", "params": {"strategy": "mean", "group_by": "group"}},
        {"action": "impute", "column": "mode", "params": {"strategy": "mode", "group_by": "group"}},
    ])
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(raw, source, output)))
    assert restored.active["B5"].value == 1.66666666666667
    assert restored.active["C5"].value == 7 and restored.active["C7"].value == 4
    assert restored.active["B7"].value == 9
    restored.close()


def test_workbook_imputation_preserves_native_donors_and_calculates_regression():
    book = Workbook()
    sheet = book.active
    sheet.append(["x", "y", "copy", "fill", "average"])
    sheet.append([1, 2, None, 7, None])
    sheet.append([2, 4, None, None, None])
    sheet.append([3, None, None, None, None])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    steps = [
        {"action": "impute", "column": "y", "params": {"strategy": "regression", "sources": ["x"]}},
        {"action": "impute", "column": "copy", "params": {"strategy": "from_column", "source": "x"}},
        {"action": "impute", "column": "fill", "params": {"strategy": "ffill"}},
        {"action": "impute", "column": "average", "params": {"strategy": "row_mean", "sources": ["x", "y"]}},
    ]
    output, _ = strict_workflow.apply_steps(source, steps)
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(raw, source, output)))
    assert restored.active["B4"].value == 6
    assert restored.active["C3"].value == 2 and restored.active["D4"].value == 7
    assert restored.active["E4"].value == 4.5
    restored.close()


def test_workbook_imputation_populates_inserted_rows_and_columns():
    book = Workbook()
    book.active.append(["name", "id"])
    book.active.append(["Alice", "001"])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    source = strict_workbook.read_xlsx(raw)
    steps = [
        {"action": "insert_row", "column": None, "params": {"row": 3}},
        {"action": "insert_column", "column": None, "params": {"position": 3, "new_name": "value"}},
        {"action": "impute", "column": "value", "params": {"strategy": "constant", "value": 42}},
    ]
    output, _ = strict_workflow.apply_steps(source, steps)
    restored = load_workbook(io.BytesIO(strict_workbook.write_xlsx(raw, source, output)))
    assert restored.active["C1"].value == "value"
    assert restored.active["C2"].value == 42 and restored.active["C3"].value == 42
    restored.close()


def test_workbook_rejects_unsafe_text_and_timezone_cast():
    raw = workbook_bytes()
    source = strict_workbook.read_xlsx(raw)
    for value in ("\x01", "x" * 32768):
        output = strict_workflow.WorkflowTable(source.columns, [[value, "001"]])
        with pytest.raises(strict_workflow.WorkflowValidationError, match="text"):
            strict_workbook.write_xlsx(raw, source, output)
    table = strict_workflow.WorkflowTable(["v"], [["2025-01-01T10:00:00+01:00"]],
                                          row_ids=[2], column_ids=[1])
    with pytest.raises(strict_workflow.WorkflowValidationError, match="timezone"):
        strict_workflow.apply_steps(table, [{"action": "cast", "column": "v", "params": {"to": "datetime"}}])


def test_multisheet_typed_cells_are_preserved_and_selection_required():
    book = Workbook()
    book.active.title = "Summary"
    book.active.append(["note"])
    book.active.append(["Untouched"])
    sheet = book.create_sheet("Customers")
    sheet.append(["name", "number", "date", "flag", "empty"])
    sheet.append([" Alice ", 42, datetime(2025, 1, 2), False, None])
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    raw = stream.getvalue()
    assert strict_workbook.list_sheets(raw) == ["Summary", "Customers"]
    with pytest.raises(strict_workflow.WorkflowValidationError, match="Select a worksheet"):
        strict_workbook.read_xlsx(raw)
    source = strict_workbook.read_xlsx(raw, "Customers")
    output, _ = strict_workflow.apply_steps(source, [
        {"action": "normalize", "column": "name", "params": {"case": "lower"}},
    ])
    result = strict_workbook.write_xlsx(raw, source, output, "Customers")
    with zipfile.ZipFile(io.BytesIO(raw)) as before, zipfile.ZipFile(io.BytesIO(result)) as after:
        assert before.read("xl/worksheets/sheet1.xml") == after.read("xl/worksheets/sheet1.xml")
    restored = load_workbook(io.BytesIO(result))
    assert restored["Summary"]["A2"].value == "Untouched"
    assert [restored["Customers"].cell(2, col).value for col in range(1, 6)] == [
        "alice", 42, datetime(2025, 1, 2), False, None,
    ]
    restored.close()
    with pytest.raises(strict_workflow.WorkflowValidationError, match="requires text"):
        strict_workflow.apply_steps(source, [
            {"action": "normalize", "column": "number", "params": {"case": "upper"}},
        ])
