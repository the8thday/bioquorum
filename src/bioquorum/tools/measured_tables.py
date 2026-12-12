"""Read explicit spreadsheet cells without evaluating workbook content."""

import csv
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


@dataclass(frozen=True, slots=True)
class ExcelNumber:
    raw: str
    format_id: int

    def for_field(self, role: str) -> str:
        # A number's stored magnitude need not be its displayed identifier (e.g. 007).
        if role in {"candidate", "construct", "batch"} and (
            self.format_id != 0 or not re.fullmatch(r"0|[1-9][0-9]{0,10}", self.raw)
        ):
            raise ValueError("Use a text cell for the Excel identifier to preserve its spelling")
        return self.raw


type Cell = str | ExcelNumber | None
type Row = tuple[int, list[Cell]]
_MAX_ROWS = 5000
_MAX_COLS = 256
_MAX_BYTES = 16 * 1024 * 1024
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})")


def column_letters(index: int) -> str:
    letters = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _xml(archive: ZipFile, name: str):
    raw = archive.read(name)
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper() or b"\0" in raw:
        raise ValueError("Unsupported workbook XML declarations or encoding")
    return ET.fromstring(raw)


def _strings(node) -> str:
    # Phonetic annotations are separate from the displayed shared/inline string.
    return "".join(
        n.text or "" for n in [*node.findall(_NS + "t"), *node.findall(f"{_NS}r/{_NS}t")]
    )


def _ordinary_styles(archive: ZipFile) -> dict[int, int]:
    """Reject number formats that change the displayed magnitude or turn it into a date."""
    if "xl/styles.xml" not in archive.namelist():
        return {0: 0}
    styles = _xml(archive, "xl/styles.xml")
    custom = {
        int(item.get("numFmtId", "-1")): item.get("formatCode", "")
        for item in styles.findall(f"{_NS}numFmts/{_NS}numFmt")
    }
    supported = {}
    for index, item in enumerate(styles.findall(f"{_NS}cellXfs/{_NS}xf")):
        code = int(item.get("numFmtId", "0"))
        if code in {0, 1, 2, 3, 4, 11, 48, 49} or re.fullmatch(
            r"(?:#,##)?[0#]+(?:[.][0#]+)?(?:[Ee][+\-]?[0#]+)?", custom.get(code, "")
        ):
            supported[index] = code
    return supported


def _xml_rows(archive: ZipFile, sheet: str) -> list[Row]:
    manifest = archive.infolist()
    if (
        len(manifest) > 1024
        or len(set(archive.namelist())) != len(manifest)
        or sum(m.file_size for m in manifest) > _MAX_BYTES
        or any(m.flag_bits & 1 for m in manifest)
    ):
        raise ValueError("Workbook exceeds supported limits or is encrypted")
    workbook = _xml(archive, "xl/workbook.xml")
    matches = [
        node for node in workbook.findall(f"{_NS}sheets/{_NS}sheet") if node.get("name") == sheet
    ]
    if len(matches) != 1 or not sheet:
        raise ValueError("Select the exact worksheet named by the mapping")
    rel_id = matches[0].get(_REL)
    rels = _xml(archive, "xl/_rels/workbook.xml.rels")
    paths = [
        r.get("Target", "")
        for r in rels
        if r.get("Id") == rel_id
        and not r.get("TargetMode")
        and r.get("Type", "").endswith("/worksheet")
    ]
    if len(paths) != 1:
        raise ValueError("Worksheet has no unique local relationship")
    part = paths[0]
    path = posixpath.normpath(
        part.lstrip("/") if part.startswith("/") else posixpath.join("xl", part)
    )
    if not path.startswith("xl/worksheets/"):
        raise ValueError("Unsupported worksheet location")
    strings = (
        [_strings(n) for n in _xml(archive, "xl/sharedStrings.xml").findall(_NS + "si")]
        if "xl/sharedStrings.xml" in archive.namelist()
        else []
    )
    ordinary = _ordinary_styles(archive)
    data = _xml(archive, path)
    column_styles: dict[int, str] = {}
    for col in data.findall(f"{_NS}cols/{_NS}col"):
        if (style := col.get("style")) is not None:
            first, last = int(col.attrib["min"]), int(col.attrib["max"])
            for index in range(max(1, first), min(last, _MAX_COLS) + 1):
                column_styles[index] = style
    rows: list[Row] = []
    previous = 0
    for row in data.findall(f"{_NS}sheetData/{_NS}row"):
        number = int(row.get("r", str(previous + 1)))
        if number <= previous or number > 1048576:
            raise ValueError("Invalid worksheet row coordinate")
        previous = number
        values: list[Cell] = []
        for cell in row.findall(_NS + "c"):
            addr = _CELL.fullmatch(cell.get("r", ""))
            if not addr or int(addr[2]) != number:
                raise ValueError("Invalid worksheet cell coordinate")
            column = 0
            for letter in addr[1]:
                column = column * 26 + ord(letter) - 64
            if not len(values) < column <= _MAX_COLS:
                raise ValueError("Duplicate, unsorted or out-of-range worksheet cell")
            kind = cell.get("t", "n")
            value = cell.findtext(_NS + "v", "")
            inline = cell.find(_NS + "is")
            style = int(cell.get("s", row.get("s", column_styles.get(column, "0"))))
            if (
                cell.find(_NS + "f") is not None
                or kind not in ("n", "s", "inlineStr", "str")
                or (kind == "n" and style not in ordinary)
            ):
                val = None
            elif kind == "s":
                index = int(value)
                if not 0 <= index < len(strings):
                    raise ValueError("Invalid shared string index")
                val = strings[index]
            elif kind == "inlineStr":
                val = _strings(inline) if inline is not None else ""
            elif kind == "n" and value:
                val = ExcelNumber(value, ordinary[style])
            else:
                val = value
            values.extend([""] * (column - len(values) - 1))
            values.append(val)
        if any(not isinstance(v, str) or v.strip() for v in values):
            rows.append((number, values))
            if len(rows) > _MAX_ROWS:
                raise ValueError("Too many spreadsheet rows for one import")
    return rows


def read_table(path: Path, suffix: str, sheet: str) -> list[Row]:
    if path.stat().st_size > _MAX_BYTES:
        raise ValueError("Table exceeds the supported file size")
    if suffix == ".xlsx":
        try:
            with ZipFile(path) as archive:
                return _xml_rows(archive, sheet)
        except (BadZipFile, ET.ParseError, KeyError, IndexError, RuntimeError, OSError):
            raise ValueError("Could not read this XLSX worksheet") from None
    if suffix != ".csv" or (sheet and sheet != "CSV"):
        raise ValueError("Choose a CSV table or an explicitly named XLSX worksheet")
    rows: list[Row] = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for number, row in enumerate(csv.reader(stream, strict=True), 1):
                if len(row) > _MAX_COLS or number > _MAX_ROWS:
                    raise ValueError("CSV exceeds supported row or column limits")
                if any(value.strip() for value in row):
                    rows.append((number, list(row)))
    except (UnicodeError, csv.Error):
        raise ValueError("Could not decode a UTF-8 CSV table") from None
    return rows
