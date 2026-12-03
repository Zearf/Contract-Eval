"""Read estimate reports, suggest title matches, and export measure workbooks."""

import io
import re
import struct
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from documents import is_excel_text, is_quantity
from net import AppError


HEADERS = (
    "Category", "Cost Code", "Title", "Parent Group", "Description", "Unit", "Cost Type",
    "Builder Cost", "Unit Price", "Client Price", "Total Price", "Contract Quantity",
    "Measure 1 Quantity", "Measure 2 Quantity", "Final Quantity", "Note 1", "Note 2",
)
REQUIRED = {"title", "quantity"}
QUANTITY_COLUMNS = {11, 12, 13, 14}
MAX_ROWS = 2000
OLE = bytes.fromhex("D0CF11E0A1B11AE1")


@dataclass
class Estimate:
    name: str
    rows: list

    def items(self):
        return [{"id": index, "title": row[2], "group": row[3], "cost_code": row[1], "contract_qty": row[11]}
                for index, row in enumerate(self.rows)]


def key(value):
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(re.findall(r"[^\W_]+", normalized))


def field_name(value):
    name = key(value)
    aliases = {"contract quantity": "quantity", "contract qty": "quantity",
               "measure 1 qty": "measure 1 quantity", "measure 2 qty": "measure 2 quantity",
               "final qty": "final quantity", "qty": "quantity"}
    return aliases.get(name, name)


def number_if_possible(value):
    if not isinstance(value, str):
        return value
    candidate = value.strip()
    if re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|[+-]?\.\d+", candidate):
        numeric = float(candidate.replace(",", ""))
        if is_quantity(numeric):
            return int(numeric) if numeric.is_integer() else numeric
    return value


def estimate_from_sheets(name, sheets):
    for sheet_rows in sheets:
        iterator = iter(sheet_rows)
        for row_num, values in enumerate(iterator, start=1):
            columns = {field_name(value): index for index, value in enumerate(values) if value is not None}
            if REQUIRED <= columns.keys():
                break
            if row_num >= 50:
                break
        else:
            continue
        if not REQUIRED <= columns.keys():
            continue
        positions = [columns.get(field_name(header)) for header in HEADERS]
        records = []
        for values in iterator:
            record = [values[index] if index is not None and index < len(values) else None for index in positions]
            if not isinstance(record[2], str) or not record[2].strip():
                continue
            if all(value is None or value == "" for value in record[:2]) and key(record[2]) in {"total", "subtotal", "grand total"}:
                continue
            for column in QUANTITY_COLUMNS:
                record[column] = number_if_possible(record[column])
            records.append(record)
            if len(records) > MAX_ROWS:
                raise AppError(f"Choose an estimate with at most {MAX_ROWS:,} item rows.")
        if records:
            filename = PurePath(name.replace("\\", "/")).name or "Estimate.xlsx"
            return Estimate(filename, records)
    raise AppError("Couldn't find estimate items. The worksheet needs Title and Quantity or Contract Quantity columns.")


def read_estimate(name, data):
    if data.startswith(OLE) and name.lower().endswith(".xls"):
        try:
            import xlrd
        except ImportError:
            raise AppError("The server needs the xlrd dependency to read .xls estimates.", 503) from None
        try:
            book = xlrd.open_workbook(file_contents=data, on_demand=True)
            try:
                def sheet_rows(sheet):
                    return (sheet.row_values(index) for index in range(sheet.nrows))

                return estimate_from_sheets(name, (sheet_rows(book.sheet_by_index(index))
                                                   for index in range(book.nsheets)))
            finally:
                book.release_resources()
        except (ValueError, OSError, struct.error, xlrd.biffh.XLRDError):
            raise AppError("This .xls estimate couldn't be opened. Try saving it as .xlsx and uploading it again.") from None
    if not name.lower().endswith(".xlsx") or not data.startswith(b"PK"):
        raise AppError("Choose an Excel estimate in .xls or .xlsx format.")
    try:
        with ZipFile(io.BytesIO(data)) as container:
            if sum(entry.file_size for entry in container.infolist()) > 50 * 1024 * 1024:
                raise AppError("The estimate is too large after unpacking. Choose a smaller workbook.", 413)
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            return estimate_from_sheets(name, (sheet.values for sheet in book.worksheets))
        finally:
            book.close()
    except (BadZipFile, InvalidFileException, KeyError, ValueError, OSError, SyntaxError):
        raise AppError("This .xlsx estimate couldn't be opened. Try an undamaged copy.") from None


def match_estimate(rows, estimate):
    titles = [(index, key(row[2])) for index, row in enumerate(estimate.rows) if key(row[2])]
    result = []
    for row in rows:
        item = key(row.get("item_name"))
        exact = [index for index, title in titles if item and item == title]
        if len(exact) == 1:
            result.append(dict(row, match_kind="exact", estimate_item=exact[0]))
            continue
        options = []
        item_words = set(item.split())
        if item_words:
            for index, title in titles:
                title_words = set(title.split())
                shared = len(item_words & title_words)
                if not shared and min(len(item), len(title)) * 1.4 < max(len(item), len(title)):
                    continue
                overlap = 2 * shared / (len(item_words) + len(title_words))
                similarity = SequenceMatcher(None, item, title, autojunk=False).ratio()
                score = max(overlap if shared >= 2 else 0, similarity)
                if title.startswith(item + " ") or item.startswith(title + " "):
                    score = max(score, .85)
                if score >= .65:
                    options.append((score, index))
        options.sort(key=lambda option: (-option[0], option[1]))
        suggestions = exact or [index for _, index in options[:5]]
        result.append(dict(row, match_kind="possible" if suggestions else "missing", suggestions=suggestions))
    return result


def checked_text(value, label, required=False):
    if not is_excel_text(value) or (required and not value.strip()):
        raise AppError(f"Enter a valid {label} before downloading.")
    return value.strip()


def merge_measure(estimate, annotations, measure):
    if type(measure) is not int or measure not in (1, 2):
        raise AppError("Select Measure 1 or Measure 2.")
    if not isinstance(annotations, list) or len(annotations) > MAX_ROWS:
        raise AppError("The reviewed estimate rows couldn't be read.")
    rows = [row.copy() for row in estimate.rows]
    used = set()
    for annotation in annotations:
        if not isinstance(annotation, dict) or annotation.get("review_issue"):
            raise AppError("Resolve all proposal items that need review before exporting.")
        title = checked_text(annotation.get("item_name"), "proposal item name", True)
        note = checked_text(annotation.get("note", ""), "note")
        quantity = annotation.get("actual_qty")
        if (quantity is None and not note) or (quantity is not None and not is_quantity(quantity)):
            raise AppError("Enter a measured quantity or note for each proposal item.")
        target = annotation.get("estimate_item")
        if target == "new":
            baseline = annotation.get("contract_qty")
            if baseline is not None and not is_quantity(baseline):
                raise AppError("Enter a valid contract quantity for the new estimate item.")
            item = [None] * len(HEADERS)
            item[2], item[11] = title, baseline
            rows.append(item)
        else:
            if type(target) is not int or not 0 <= target < len(estimate.rows):
                raise AppError("Match every proposal item to an estimate item or choose Add as new.")
            if target in used:
                raise AppError("Two proposal items are assigned to the same estimate row. Review the duplicates before exporting.")
            used.add(target)
            item = rows[target]
            if "estimate_title" in annotation:
                item[2] = checked_text(annotation["estimate_title"], "estimate title", True)
        if quantity is not None:
            item[11 + measure] = quantity
        if note:
            item[14 + measure] = note
    return rows


def estimate_workbook_bytes(estimate, annotations, measure):
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="164E42")
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.row_dimensions[1].height = 30
    for values in merge_measure(estimate, annotations, measure):
        safe_values = [value if not isinstance(value, str) or is_excel_text(value) else None for value in values]
        sheet.append(safe_values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            if cell.column in (1, 2, 3, 5, 16, 17):
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            if cell.column in (8, 9, 10, 11) and is_quantity(cell.value):
                cell.number_format = '"$"#,##0.00'
        # Wrapped estimate labels and notes stay readable in the exported table.
        widths = ((0, 36), (1, 42), (2, 62), (4, 45), (15, 40), (16, 40))
        lines = max(sum(max(1, (len(line) + width - 1) // width) for line in str(values[index] or "").split("\n"))
                    for index, width in widths)
        sheet.row_dimensions[sheet.max_row].height = min(405, 15 * lines)
    for index, width in enumerate((37, 44, 64, 21, 47, 12, 15, 16, 16, 16, 16, 17, 17, 17, 16, 42, 42), 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    with io.BytesIO() as output:
        book.save(output)
        return output.getvalue()
