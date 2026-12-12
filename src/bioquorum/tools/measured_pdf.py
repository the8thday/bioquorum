"""Read bounded, page-specific PDF text offline and verify reported scalar quantities."""

import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

_MAX_PAGES = 500
_MAX_TEXT = 4 * 1024 * 1024
_PDFKIT = """
ObjC.import('PDFKit');
function run(args) {
    const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(args[0]));
    const count = Number(doc.pageCount);
    if (doc.isLocked || !count || count > 500) throw new Error('Unreadable PDF');
    const pages = [];
    let size = 0;
    for (let i = 0; i < count; i++) {
        const page = doc.pageAtIndex(i);
        const text = ObjC.unwrap(page.string) || '';
        size += text.length;
        if (size > 4 * 1024 * 1024) throw new Error('PDF text limit');
        pages.push(text);
    }
    return JSON.stringify(pages);
}
"""


def _output(command: list[str]) -> bytes:
    """Limit bytes and elapsed time even if an external reader produces excessive output."""
    with subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        assert proc.stdout is not None
        try:
            data = bytearray()
            deadline = time.monotonic() + 20
            with selectors.DefaultSelector() as poll:
                poll.register(proc.stdout, selectors.EVENT_READ)
                while poll.select(max(0, deadline - time.monotonic())):
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        if proc.wait(timeout=max(0, deadline - time.monotonic())):
                            raise ValueError(
                                "Could not decode the PDF; check its format or encryption"
                            )
                        return bytes(data)
                    data.extend(chunk)
                    if len(data) > _MAX_TEXT:
                        raise ValueError("PDF text exceeds the supported size")
                    if time.monotonic() >= deadline:
                        break
            raise ValueError("PDF text extraction exceeded its time limit")
        except subprocess.TimeoutExpired:
            raise ValueError("PDF text extraction exceeded its time limit") from None
        finally:
            if proc.poll() is None:
                proc.kill()


def pdf_pages(path: Path) -> list[str]:
    """Read the original page order. Blank pages remain blank; parse errors are distinct."""
    with path.open("rb") as stream:
        if b"%PDF-" not in stream.read(1024):
            raise ValueError("The registered material is not a PDF")
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("PDF exceeds the supported file size")
    parser = shutil.which("pdftotext")
    try:
        if parser:
            raw = _output(
                [parser, "-layout", "-enc", "UTF-8", "-l", str(_MAX_PAGES + 1), str(path), "-"]
            )
            text = raw.decode("utf-8")
            if not text.endswith("\f"):
                raise ValueError("PDF reader did not preserve page boundaries")
            pages = text[:-1].split("\f")
        elif sys.platform == "darwin":
            raw = _output(["/usr/bin/osascript", "-l", "JavaScript", "-e", _PDFKIT, str(path)])
            pages = json.loads(raw)
        else:
            raise ValueError(
                "PDF extraction requires the local pdftotext executable or macOS PDFKit"
            )
    except (UnicodeError, json.JSONDecodeError, OSError):
        raise ValueError("The local PDF reader could not extract the registered document") from None
    if (
        not isinstance(pages, list)
        or not 1 <= len(pages) <= _MAX_PAGES
        or not all(isinstance(s, str) for s in pages)
    ):
        raise ValueError("PDF has an unsupported page count or text encoding")
    return pages


_NUMBER = r"[+\-\u2212]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-\u2212]?\d+)?"
# Qualifiers are checked against the full page, including context a proposed quote omitted.
_PREFIX = re.compile(
    r"(?:[<>]\s*=?|[≤≥~≈≃±]|\+/-|\b(?:to|(?:less|more|greater|fewer) than|at least|at most|"
    r"under|over|approximately|between|up to|below|above)|[\u2013\u2014]|\s[-\u2212+]\s|\d\s*(?:-|\.\.)|"
    r"\d\s*\^|(?<!\w)\d+[\s,.'\u2019]|(?:低于|高于|小于|大于|至多|至少|不超过|约))\s*$",
    re.I,
)
_LIMIT = (
    r"\b(?:or|and) (?:less|more|greater|fewer|lower|higher|smaller|larger|below|above|under|over)\b"
    r"|\b(?:max(?:imum)?|min(?:imum)?)\b|(?:及|或)?以[上下]"
)
_SUFFIX = re.compile(
    r"^\s*(?:[±~≈/\u2044\u2215·⋅\u00d7*^%⁻⁺]|\+/-|per\b|[a-zµμ]+(?:⁻|[\^\u2212-])\s*[\d¹²³]|"
    r"(?:[-\u2013\u2014]|\bto\b|\.\.)\s*[+\-\u2212]?\d|[,(]?\s*(?:" + _LIMIT + r"))",
    re.I,
)


def verify_excerpt(
    pages: list[str], page: int, quote: str, value: int | float, unit: str
) -> str | None:
    """Require literal page text plus a complete, unqualified number and its stated unit."""
    if not 1 <= page <= len(pages):
        return "Page number is outside the registered PDF"
    source = " ".join(pages[page - 1].split())
    excerpt = " ".join(quote.split())
    if len(excerpt) < 8:
        return "Include at least eight characters of literal page text"
    if excerpt not in source:
        return "The exact excerpt was not found on the stated page"
    if re.search(_LIMIT, unit, re.I):
        return "The reported unit contains a limit"
    quantity = re.compile(
        r"(?<![\w.,+\u2212\-])(" + _NUMBER + r")\s*" + re.escape(unit) + r"(?![\w/%])"
    )
    for match in quantity.finditer(excerpt):
        try:
            if len(match[1]) > 80 or Decimal(match[1].replace("\u2212", "-")) != Decimal(
                str(value)
            ):
                continue
        except InvalidOperation:
            continue
        for occurrence in re.finditer(re.escape(excerpt), source):
            start, end = occurrence.start() + match.start(), occurrence.start() + match.end()
            # A literal substring can still clip a larger number, a unit or an inequality.
            if (
                re.search(r"[\w.,+\u2212\-]$", source[max(0, start - 1) : start])
                or re.match(r"[\w/%]", source[end : end + 1])
                or _PREFIX.search(source[max(0, start - 64) : start])
                or _SUFFIX.match(source[end : end + 64])
            ):
                # An identical excerpt elsewhere on this page cannot disambiguate the value.
                break
        else:
            return None
    return "The excerpt does not support that exact scalar and unit"
