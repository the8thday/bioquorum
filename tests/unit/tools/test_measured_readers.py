"""Mechanical evidence checks on the bytes of registered laboratory reports."""

import io
import sys
from pathlib import Path
from shutil import which
from zipfile import ZipFile

import pytest

from bioquorum.tools.measured_pdf import pdf_pages, verify_excerpt
from bioquorum.tools.measured_tables import read_table


def text_pdf(pages: list[str]) -> bytes:
    """Create a small valid PDF with real page objects, content streams and xref."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    children = []
    for text in pages:
        children.append(f"{len(objects) + 1} 0 R")
        stream_id = len(objects) + 2
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {stream_id} 0 R >>".encode()
        )
        content = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode()
        objects.append(
            f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream"
        )
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(children)}] /Count {len(children)} >>".encode()
    buf = io.BytesIO(b"%PDF-1.4\n")
    buf.seek(0, 2)
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(buf.tell())
        buf.write(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        buf.write(f"{offset:010} 00000 n \n".encode())
    buf.write(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return buf.getvalue()


@pytest.mark.skipif(
    not (sys.platform == "darwin" or which("pdftotext")),
    reason="requires local PDF text extraction",
)
def test_reads_two_real_pdf_pages_and_distinguishes_scans_from_bad_files(tmp_path: Path):
    pdf = tmp_path / "source"
    pdf.write_bytes(text_pdf(["Clone M, KD = 2.40 nM.", ""]))
    pages = pdf_pages(pdf)
    assert len(pages) == 2 and not pages[1].strip()
    assert verify_excerpt(pages, 1, "Clone M, KD = 2.40 nM.", 2.4, "nM") is None
    assert verify_excerpt(pages, 2, "Clone M, KD = 2.40 nM.", 2.4, "nM")
    assert verify_excerpt(pages, 1, "clone M, KD = 2.40 nM.", 2.4, "nM")
    pdf.write_bytes(b"%PDF-1.4\n invalid")
    with pytest.raises(ValueError):
        pdf_pages(pdf)


@pytest.mark.parametrize(
    "reported,value",
    [
        ("12.0 nM", 2),
        ("2.5 nM", 2),
        ("-2 nM", 2),
        ("1e2 nM", 2),
        ("< 2 nM", 2),
        ("1 to 2 nM", 2),
        ("1\u20132 nM", 2),
        ("1 +/- 2 nM", 2),
        ("2 nM to 4 nM", 2),
        ("1,002 nM", 2),
        ("22 nM/mg", 22),
    ],
)
def test_proposed_scalar_must_match_the_entire_reported_quantity(reported, value):
    quote = f"Clone seven reported {reported}"
    assert verify_excerpt([quote], 1, quote, value, "nM")


def test_csv_reader_keeps_physical_cells_and_blank_rows(tmp_path: Path):
    table = tmp_path / "table"
    table.write_bytes(b'\xef\xbb\xbfSample,Value,Unit\r\n\r\n"Clone, 7",2.00,nM\r\n')
    assert read_table(table, ".csv", "") == [
        (1, ["Sample", "Value", "Unit"]),
        (3, ["Clone, 7", "2.00", "nM"]),
    ]


def xlsx(path: Path, sheet: str, cells: str):
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{ns}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{sheet}" sheetId="1" r:id="rId4"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet3.xml"/></Relationships>',
        )
        archive.writestr("xl/sharedStrings.xml", f'<sst xmlns="{ns}"><si><t>Sample</t></si></sst>')
        archive.writestr(
            "xl/worksheets/sheet3.xml",
            f'<worksheet xmlns="{ns}"><sheetData>{cells}</sheetData></worksheet>',
        )


def test_xlsx_resolves_named_sheet_sparse_cells_strings_and_rejects_formula_as_a_value(tmp_path):
    path = tmp_path / "table"
    xlsx(
        path,
        "Assays",
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>Reading</t></is></c></row><row r="9"><c r="A9" t="inlineStr"><is><r><t>Clone </t></r><r><t>M</t></r></is></c><c r="C9"><f>6/2</f><v>3</v></c></row>',
    )
    rows = read_table(path, ".xlsx", "Assays")
    assert rows[0] == (1, ["Sample", "", "Reading"])
    assert rows[1][0] == 9 and rows[1][1][0] == "Clone M" and rows[1][1][2] is None
    with pytest.raises(ValueError):
        read_table(path, ".xlsx", "Missing")


@pytest.mark.parametrize(
    "source,quote",
    [
        ("Artifact KD <= 2.0 nM today", "2.0 nM today"),
        ("Artifact KD > = 2.0 nM today", "2.0 nM today"),
        ("Artifact KD 1.0 nM \u2013 2.0 nM today", "2.0 nM today"),
        ("Artifact KD 1e2.0 nM today", "2.0 nM today"),
    ],
)
def test_pdf_truncated_quote_cannot_remove_a_qualifier(source, quote):
    assert verify_excerpt([source], 1, quote, 2, "nM")


def test_reported_exponent_sign_and_fraction_survive_mechanical_verification():
    quote = "Reference result = -2.10E-03 nM."
    assert verify_excerpt([quote], 1, quote, -0.0021, "nM") is None


def test_percent_formatted_excel_cells_do_not_become_unscaled_measurements(tmp_path):
    path = tmp_path / "table"
    xlsx(path, "Assay", '<row r="1"><c r="A1" s="1"><v>0.42</v></c></row>')
    with ZipFile(path, "a") as z:
        z.writestr(
            "xl/styles.xml",
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><cellXfs><xf numFmtId="0"/><xf numFmtId="10"/></cellXfs></styleSheet>',
        )
    assert read_table(path, ".xlsx", "Assay") == [(1, [None])]


@pytest.mark.parametrize(
    "source,quote,number",
    [
        ("Reading 1 234 nM in buffer", "234 nM in buffer", 234),
        ("Reading 1\u202f234.56 nM in buffer", "234.56 nM in buffer", 234.56),
        ("Reading 1 234 nM in buffer", "Reading 1 234 nM in buffer", 234),
        ("Reading 1, 234 nM in buffer", "234 nM in buffer", 234),
        ("Reading 1.2 x 10^-3 nM in buffer", "-3 nM in buffer", -3),
        ("Reading 2 nM / mg", "Reading 2 nM", 2),
        ("Reading 2 nM per mg", "Reading 2 nM", 2),
        ("Reading 2 nM · s", "Reading 2 nM", 2),
        ("Reading 2 nM mg⁻¹", "Reading 2 nM", 2),
        ("Reading 3 nM or less", "Reading 3 nM", 3),
        ("Reading 3 nM (or less)", "Reading 3 nM", 3),
        ("Reading 3 nM, or less", "Reading 3 nM", 3),
        ("Reading 3 nM ± 0.1 nM in buffer", "0.1 nM in buffer", 0.1),
        ("Reading 3 nM or greater", "Reading 3 nM", 3),
        ("Reading 3 nM and above", "Reading 3 nM", 3),
        ("Reading 3 nM or less", "Reading 3 nM or less", 3),
        ("Reading no more than 3 nM in buffer", "3 nM in buffer", 3),
        ("Reading 3 nM ± 0.1 nM", "Reading 3 nM", 3),
        ("Reading 3 nM or less. Reading 3 nM in buffer", "Reading 3 nM", 3),
    ],
)
def test_page_context_rejects_incomplete_or_ambiguous_scalar(source, quote, number):
    assert verify_excerpt([source], 1, quote, number, "nM")


@pytest.mark.parametrize("unit", ["nM", "nM / mg", "mg/mL", "nM · s", "nM per mg"])
def test_exact_compound_quantities_still_pass(unit):
    quote = f"Clone A7 reports 3 {unit} in buffer."
    assert verify_excerpt([quote], 1, quote, 3, unit) is None
