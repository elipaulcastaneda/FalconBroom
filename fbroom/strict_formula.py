"""Bounded, local calculation of a conservative subset of workbook formulas."""

import re
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from openpyxl.formula import Tokenizer
from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.utils import column_index_from_string, get_column_letter


CELL_REFERENCE = re.compile(
    r"(?:(?:'((?:[^']|'')+)'|([^'!]+))!)?"
    r"(\$?)([A-Za-z]{1,3})(\$?)([1-9][0-9]*)"
    r"(?::(\$?)([A-Za-z]{1,3})(\$?)([1-9][0-9]*))?"
)
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_LIMIT = 999_999_999_999_999
_BUDGET = 200_000
_MAX_DEPTH = 12


def sheet_key(name: str) -> str:
    return name.lower() if name.isascii() else name


class _Unsupported(Exception):
    pass


def _integer(value):
    try:
        number = Decimal(value)
        if not number.is_finite() or number.copy_abs() > _LIMIT or number != number.to_integral_value():
            raise _Unsupported()
        return int(number)
    except (InvalidOperation, ValueError):
        raise _Unsupported() from None


def _bounded(value):
    if abs(value) > _LIMIT:
        raise _Unsupported()
    return value


class _Calculator:
    def __init__(self, sheets):
        self.sheets = {sheet_key(name): {
            cell.get("r"): cell for cell in root.findall(f".//{{{_NS}}}c")
        } for name, root in sheets.items()}
        self.results = {}
        self.active = set()
        self.budget = _BUDGET

    def spend(self):
        self.budget -= 1
        if self.budget < 0:
            raise _Unsupported()

    def reference(self, value, sheet):
        match = CELL_REFERENCE.fullmatch(value)
        if not match:
            raise _Unsupported()
        quoted, plain, _, col, _, row, _, col2, _, row2 = match.groups()
        if len(row) > 7 or (row2 and len(row2) > 7):
            raise _Unsupported()
        name = sheet_key(quoted.replace("''", "'") if quoted else plain or sheet)
        first_col, first_row = column_index_from_string(col.upper()), int(row)
        last_col, last_row = (column_index_from_string(col2.upper()), int(row2)) if col2 else (first_col, first_row)
        if (name not in self.sheets or first_col > last_col or first_row > last_row
                or last_col > 16384 or last_row > 1048576):
            raise _Unsupported()
        return name, first_col, first_row, last_col, last_row

    def cell(self, sheet, column, row, depth, range_value=False):
        self.spend()
        coordinate = f"{get_column_letter(column)}{row}"
        cell = self.sheets[sheet].get(coordinate)
        if cell is None:
            return 0
        if cell.find(f"{{{_NS}}}f") is not None:
            return self.formula(sheet, coordinate, depth + 1)
        kind = cell.get("t", "n")
        if kind in {"s", "inlineStr", "str", "b"} and range_value:
            return 0
        if kind not in {"n"}:
            raise _Unsupported()
        value = cell.find(f"{{{_NS}}}v")
        return _integer(value.text) if value is not None and value.text else 0

    def numeric_range_cell(self, sheet, column, row, depth):
        self.spend()
        cell = self.sheets[sheet].get(f"{get_column_letter(column)}{row}")
        if cell is None:
            return None
        if cell.find(f"{{{_NS}}}f") is not None:
            return self.formula(sheet, cell.get("r"), depth + 1)
        if cell.get("t", "n") in {"s", "inlineStr", "str", "b"}:
            return None
        if cell.get("t", "n") != "n":
            raise _Unsupported()
        value = cell.find(f"{{{_NS}}}v")
        return _integer(value.text) if value is not None and value.text else None

    def formula(self, sheet, coordinate, depth):
        key = (sheet, coordinate)
        if key in self.results:
            result = self.results[key]
            if result is None:
                raise _Unsupported()
            return result
        if depth > _MAX_DEPTH or key in self.active:
            raise _Unsupported()
        self.spend()
        self.active.add(key)
        try:
            expression = self.sheets[sheet][coordinate].find(f"{{{_NS}}}f").text
            if not expression or len(expression) > 2048:
                raise _Unsupported()
            try:
                tokens = [token for token in Tokenizer("=" + expression).items if token.type != "WHITE-SPACE"]
            except TokenizerError:
                raise _Unsupported() from None
            if len(tokens) > 128:
                raise _Unsupported()
            nesting = 0
            prefixes = 0
            for token in tokens:
                prefixes = prefixes + 1 if token.type == "OPERATOR-PREFIX" else 0
                if prefixes > 10:
                    raise _Unsupported()
                if token.type in {"PAREN", "FUNC"}:
                    nesting += 1 if token.subtype == "OPEN" else -1
                    if nesting > 10 or nesting < 0:
                        raise _Unsupported()
            if nesting:
                raise _Unsupported()
            parser = _Parser(self, tokens, sheet, depth)
            result = parser.expression()
            if parser.position != len(tokens):
                raise _Unsupported()
            self.results[key] = result
            return result
        except _Unsupported:
            self.results[key] = None
            raise
        finally:
            self.active.remove(key)


class _Parser:
    def __init__(self, calculator, tokens, sheet, depth):
        self.calculator = calculator
        self.tokens = tokens
        self.sheet = sheet
        self.depth = depth
        self.position = 0

    def peek(self):
        return self.tokens[self.position] if self.position < len(self.tokens) else None

    def take(self, kind, subtype=None):
        token = self.peek()
        if token is None or token.type != kind or (subtype is not None and token.subtype != subtype):
            raise _Unsupported()
        self.position += 1
        return token

    def expression(self):
        value = self.term()
        while self.peek() is not None and self.peek().type == "OPERATOR-INFIX" and self.peek().value in {"+", "-"}:
            operator = self.take("OPERATOR-INFIX").value
            other = self.term()
            value = _bounded(value + other if operator == "+" else value - other)
        return value

    def term(self):
        value = self.atom()
        while self.peek() is not None and self.peek().type == "OPERATOR-INFIX" and self.peek().value in {"*", "/"}:
            operator = self.take("OPERATOR-INFIX").value
            other = self.atom()
            if operator == "/":
                if other == 0 or value % other:
                    raise _Unsupported()
                value = _bounded(value // other)
            else:
                value = _bounded(value * other)
        return value

    def atom(self):
        token = self.peek()
        if token is None:
            raise _Unsupported()
        if token.type == "OPERATOR-PREFIX" and token.value in {"+", "-"}:
            self.position += 1
            value = self.atom()
            return value if token.value == "+" else _bounded(-value)
        if token.type == "PAREN" and token.subtype == "OPEN":
            self.position += 1
            value = self.expression()
            self.take("PAREN", "CLOSE")
            return value
        if token.type == "FUNC" and token.subtype == "OPEN" and token.value.upper() in {"MIN(", "MAX(", "AVERAGE("}:
            function = token.value.upper()[:-1]
            self.position += 1
            values = []
            while True:
                token = self.peek()
                following = self.tokens[self.position + 1] if self.position + 1 < len(self.tokens) else None
                if (token is not None and token.type == "OPERAND" and token.subtype == "RANGE"
                        and following is not None and (following.type, following.subtype) in {("SEP", "ARG"), ("FUNC", "CLOSE")}):
                    self.position += 1
                    sheet, c1, r1, c2, r2 = self.calculator.reference(token.value, self.sheet)
                    if (c2 - c1 + 1) * (r2 - r1 + 1) > 10_000:
                        raise _Unsupported()
                    for row in range(r1, r2 + 1):
                        for column in range(c1, c2 + 1):
                            value = self.calculator.numeric_range_cell(sheet, column, row, self.depth)
                            if value is not None:
                                values.append(value)
                else:
                    values.append(self.expression())
                token = self.peek()
                if token is not None and token.type == "SEP" and token.subtype == "ARG":
                    self.position += 1
                    continue
                self.take("FUNC", "CLOSE")
                if not values:
                    if function == "AVERAGE":
                        raise _Unsupported()
                    return 0
                if function == "MIN":
                    return min(values)
                if function == "MAX":
                    return max(values)
                total = 0
                for value in values:
                    total = _bounded(total + value)
                if total % len(values):
                    raise _Unsupported()
                return _bounded(total // len(values))
        if token.type == "FUNC" and token.subtype == "OPEN" and token.value.upper() == "SUM(":
            self.position += 1
            result = 0
            while True:
                token = self.peek()
                following = self.tokens[self.position + 1] if self.position + 1 < len(self.tokens) else None
                if (token is not None and token.type == "OPERAND" and token.subtype == "RANGE"
                        and ":" in token.value and following is not None
                        and (following.type, following.subtype) in {("SEP", "ARG"), ("FUNC", "CLOSE")}):
                    self.position += 1
                    sheet, c1, r1, c2, r2 = self.calculator.reference(token.value, self.sheet)
                    if (c2 - c1 + 1) * (r2 - r1 + 1) > 10_000:
                        raise _Unsupported()
                    for row in range(r1, r2 + 1):
                        for column in range(c1, c2 + 1):
                            result = _bounded(result + self.calculator.cell(sheet, column, row, self.depth, True))
                else:
                    result = _bounded(result + self.expression())
                token = self.peek()
                if token is not None and token.type == "SEP" and token.subtype == "ARG":
                    self.position += 1
                    continue
                self.take("FUNC", "CLOSE")
                return result
        if token.type == "OPERAND" and token.subtype == "NUMBER":
            self.position += 1
            return _integer(token.value)
        if token.type == "OPERAND" and token.subtype == "RANGE":
            self.position += 1
            sheet, c1, r1, c2, r2 = self.calculator.reference(token.value, self.sheet)
            if c1 != c2 or r1 != r2:
                raise _Unsupported()
            return self.calculator.cell(sheet, c1, r1, self.depth)
        raise _Unsupported()


def calculate_caches(sheets: dict[str, ElementTree.Element]) -> int:
    calculator = _Calculator(sheets)
    count = 0
    for sheet, cells in calculator.sheets.items():
        for coordinate, cell in cells.items():
            if cell.find(f"{{{_NS}}}f") is None:
                continue
            try:
                value = calculator.formula(sheet, coordinate, 0)
            except _Unsupported:
                continue
            cell.set("t", "n")
            cached = cell.find(f"{{{_NS}}}v")
            if cached is None:
                cached = ElementTree.SubElement(cell, f"{{{_NS}}}v")
            cached.text = str(value)
            count += 1
    return count
