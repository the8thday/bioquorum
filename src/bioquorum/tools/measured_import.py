"""Import measured evidence from a registered local report at the tool boundary (ADR-066)."""

import asyncio
import json
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, WithJsonSchema

from bioquorum.core import events as ev
from bioquorum.core.candidates import Label, LedgerRevisionConflictError
from bioquorum.core.enums import Actor, Classification, PermissionClass
from bioquorum.core.hashing import canonical_json, sha256_bytes
from bioquorum.core.ids import new_id
from bioquorum.core.measured import FiniteNumber, ImportedMeasurement, ReportMode
from bioquorum.policy.classification import allows
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import candidates, programs
from bioquorum.tools.context import ToolContext
from bioquorum.tools.measured_pdf import pdf_pages, verify_excerpt
from bioquorum.tools.measured_tables import Row, column_letters, read_table
from bioquorum.tools.spec import ToolResult, ToolSpec

TARGET = "measured-report:pdf-proposal"
READ_TARGET = "measured-report:read-page"


class SourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    material_version_id: Label


class TableInput(SourceInput):
    prior_revision: Label | None
    mapping_version_id: Label


class ReportRow(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    candidate_id: Label
    construct_id: Label | None = None
    batch_id: Label | None = None
    property_name: Label
    value: FiniteNumber
    unit: Label
    method: Label
    conditions: str = Field(default="", max_length=4000)


class QuotedRow(ReportRow):
    page: int = Field(ge=1, strict=True)
    quote: str = Field(min_length=1, max_length=4000)


class ProposalBatch(SourceInput):
    # Advertise the expected schema but validate each row independently for partial imports.
    rows: list[Annotated[dict[str, Any], WithJsonSchema(QuotedRow.model_json_schema())]] = Field(
        min_length=1, max_length=2000
    )


class OwnerPDF(ProposalBatch):
    prior_revision: Label | None


class OwnerScan(SourceInput):
    prior_revision: Label | None
    rows: list[Annotated[dict[str, Any], WithJsonSchema(ReportRow.model_json_schema())]] = Field(
        min_length=1, max_length=2000
    )


class ReadPage(SourceInput):
    page: int = Field(ge=1, strict=True)
    offset: int = Field(
        default=0, ge=0, strict=True, description="Character offset within the selected page."
    )


def _source(ctx: ToolContext[Any], version: str, *, owner: bool) -> tuple[str, dict, Path]:
    project = ctx.project_id
    if not project or ctx.verification_run or not ctx.requested_event_id:
        raise ValueError("A normal project tool invocation is required")
    if owner:
        if ctx.actor is not Actor.USER or ctx.session_id is not None:
            raise ValueError("Only the project researcher can perform this report operation")
    elif not ctx.session_id or ctx.store.session_project_id(ctx.session_id) != project:
        raise ValueError("Use a regular research session in this project")
    with ctx.store.db.connect() as conn:
        material = candidates.checked_material(conn, project, version)
    if not allows(Classification(material["classification"]), ctx.classification):
        raise ValueError("The material exceeds the active clearance")
    if not owner and (
        ctx.session_id is None
        or material["program_id"] != programs.for_session(ctx.store.db, project, ctx.session_id)
    ):
        raise ValueError("Select a material from this session's research line")
    path = ctx.require_cas().verified_path(material["hash"])
    return project, material, path


def _receipt(batch: dict) -> ToolResult:
    rejected = []
    for issue in batch["rejected"]:
        label, _, reason = issue.partition(": ")
        rejected.append({"row": label, "reason": reason})
    ids = batch["measurement_ids"]
    return ToolResult.text(
        json.dumps(
            dict(import_id=batch["id"], accepted=len(ids), rejected=rejected, measurement_ids=ids),
            ensure_ascii=False,
        )
    )


def _number(raw: str) -> int | float:
    if (
        not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", raw)
        or len(raw) > 80
    ):
        raise ValueError("Value is not a finite unqualified decimal")
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        raise ValueError("Value is outside the supported numeric range") from None
    if "e" not in raw.lower() and "." not in raw:
        return int(raw)
    value = float(parsed)
    if not parsed.is_finite() or Decimal(str(value)) != parsed:
        raise ValueError("Numeric value cannot be stored without changing its digits")
    return value


def _identity(ledger: dict):
    ids = {row["id"]: row["resolved_id"] for row in ledger["candidates"]}
    aliases: dict[str, set[str]] = defaultdict(set)
    for alias in ledger["aliases"]:
        aliases[alias["name"].casefold()].add(alias["candidate_id"])
    ownership = {name: {r["id"]: r for r in ledger[name]} for name in ("constructs", "batches")}

    def resolve(label: str, construct: str | None, batch: str | None) -> str:
        matches = {label} if label in ids else aliases.get(label.casefold(), set())
        roots = {ids[candidate_id] for candidate_id in matches}
        if len(roots) != 1:
            raise ValueError("Candidate identifier is unknown or ambiguous")
        current = next(iter(roots))
        owner = None
        for key, name in ((construct, "constructs"), (batch, "batches")):
            if key:
                item = ownership[name].get(key)
                if not item or item["resolved_id"] != current:
                    raise ValueError("Construct or batch does not belong to this candidate")
                owner = item["candidate_id"]
        if batch and construct and ownership["batches"][batch]["construct_id"] != construct:
            raise ValueError("Batch does not belong to this construct")
        if len(matches) > 1:
            if owner in matches:
                return owner
            raise ValueError("Alias belongs to multiple original candidates; specify a stable ID")
        candidate_id = next(iter(matches))
        if owner and candidate_id != current and candidate_id != owner:
            raise ValueError("The selected preparation conflicts with the original candidate")
        return candidate_id

    return resolve


def _table_rows(
    rows: list[Row], mapping: dict, ledger: dict
) -> tuple[list[ImportedMeasurement], list[str]]:
    if not rows:
        raise ValueError("The table contains no header")
    _, names = rows[0]
    headers = [v.strip() if v is not None else "" for v in names]
    indices = {}
    for role, column in mapping["columns"].items():
        if headers.count(column) != 1:
            raise ValueError("Mapped column is missing or appears more than once")
        indices[role] = headers.index(column)
    resolve = _identity(ledger)
    accepted = []
    rejected = []
    if len(rows) - 1 > 2000:
        raise ValueError("Each report import supports at most 2000 rows")
    for number, cells in rows[1:]:
        locator = f"{mapping['sheet'] or 'CSV'}!{column_letters(indices['value'] + 1)}{number}"
        try:
            fields = dict(mapping["defaults"])
            for role, index in indices.items():
                value = cells[index] if index < len(cells) else ""
                if value is None:
                    raise ValueError("Mapped cell contains a formula or unsupported Excel type")
                fields[role] = value.strip()
            construct, batch = fields.get("construct") or None, fields.get("batch") or None
            cid = resolve(fields["candidate"], construct, batch)
            row = ImportedMeasurement(
                measurement_id=new_id(),
                candidate_id=cid,
                construct_id=construct,
                batch_id=batch,
                property_name=fields["property"],
                value=_number(fields["value"]),
                unit=fields["unit"],
                method=fields["method"],
                conditions=fields.get("conditions", ""),
                locator=locator,
            )
            check_recordable_json(row.model_dump(mode="json"))
            accepted.append(row)
        except ValidationError:
            rejected.append(f"{locator}: Missing or invalid measurement fields")
        except ValueError as exc:
            rejected.append(f"{locator}: {exc}")
    return accepted, rejected


def _pdf_rows(
    pages: list[str], data: ProposalBatch | OwnerScan, ledger: dict
) -> tuple[list[ImportedMeasurement], list[str]]:
    if isinstance(data, OwnerScan) and any(p.strip() for p in pages):
        raise ValueError("The registered PDF has extractable text; verify its page and excerpt")
    resolve = _identity(ledger)
    accepted = []
    rejected = []
    mode = "scan" if isinstance(data, OwnerScan) else "pdf"

    def position(row: dict) -> tuple:
        return tuple(
            row.get(k) for k in ("locator", "page", "quote", "property_name", "value", "unit")
        )

    seen = {
        position(r)
        for r in ledger["measurements"]
        if r.get("material_version_id") == data.material_version_id and r.get("mode") == mode
    }
    for number, raw in enumerate(data.rows, 1):
        try:
            row = (
                ReportRow.model_validate(raw)
                if isinstance(data, OwnerScan)
                else QuotedRow.model_validate(raw)
            )
            cid = resolve(row.candidate_id, row.construct_id, row.batch_id)
            if isinstance(row, QuotedRow):
                if reason := verify_excerpt(pages, row.page, row.quote, row.value, row.unit):
                    raise ValueError(reason)
                locator = f"p. {row.page}"
            else:
                locator = f"Unlocated scan entry {number}"
            fields = row.model_dump()
            if isinstance(row, QuotedRow):
                text = " ".join(pages[row.page - 1].split())
                excerpt = " ".join(row.quote.split())
                index = text.find(excerpt)
                if index >= 0 and text.find(excerpt, index + 1) == -1:
                    fields.update(quote_start=index, quote_end=index + len(excerpt))
            fields.update(candidate_id=cid, measurement_id=new_id(), locator=locator)
            check_recordable_json(fields)
            item = ImportedMeasurement.model_validate(fields)
            key = position(fields)
            if key in seen:
                raise ValueError("This source location and measurement was already included")
            seen.add(key)
            accepted.append(item)
        except ValidationError:
            rejected.append(f"{number}: Missing or invalid measurement or page fields")
        except ValueError as exc:
            rejected.append(f"{number}: {exc}")
    return accepted, rejected


async def _import(
    data: TableInput | ProposalBatch | OwnerScan, ctx: ToolContext[Any]
) -> ToolResult:
    owner = isinstance(data, (TableInput, OwnerPDF, OwnerScan))
    mode: ReportMode = (
        "table"
        if isinstance(data, TableInput)
        else ("scan" if isinstance(data, OwnerScan) else "pdf")
    )
    pid, material, path = _source(ctx, data.material_version_id, owner=owner)
    args = data.model_dump(exclude={"prior_revision"})
    check_recordable_json(args)
    request_key = sha256_bytes(canonical_json({"mode": mode, **args}))
    ledger = candidates.ledger(ctx.store.db, pid)

    def previous(view: dict):
        return next((r for r in view["imports"] if r["request_key"] == request_key), None)

    if saved := previous(ledger):
        return _receipt(saved)
    revision = ledger["revision"]
    if isinstance(data, (TableInput, OwnerPDF, OwnerScan)) and data.prior_revision != revision:
        raise LedgerRevisionConflictError("Candidate ledger changed; reload before importing")
    suffix = Path(material["name"]).suffix.casefold()
    mapping_id = None
    if isinstance(data, TableInput):
        mapping_id = data.mapping_version_id
        mapping = next((m for m in ledger["mappings"] if m["id"] == mapping_id), None)
        if not mapping:
            raise ValueError("The column mapping does not belong to this project")
        rows = await asyncio.to_thread(read_table, path, suffix, mapping["sheet"])
        accepted, rejected = _table_rows(rows, mapping, ledger)
    else:
        if suffix != ".pdf":
            raise ValueError("Select a registered PDF file")
        pages = await asyncio.to_thread(pdf_pages, path)
        accepted, rejected = _pdf_rows(pages, data, ledger)
    event = ev.MeasuredReportImported(
        project_id=pid,
        prior_revision=revision,
        import_id=new_id(),
        request_key=request_key,
        material_version_id=data.material_version_id,
        source_hash=material["hash"],
        mode=mode,
        mapping_id=mapping_id,
        rows=accepted,
        rejected=rejected,
    )
    try:
        ctx.store.append(
            event, session_id=None, actor=Actor.TOOL, causation_id=ctx.requested_event_id
        )
    except LedgerRevisionConflictError:
        if saved := previous(candidates.ledger(ctx.store.db, pid)):
            return _receipt(saved)
        raise
    return _receipt(
        {
            "id": event.import_id,
            "measurement_ids": [r.measurement_id for r in accepted],
            "rejected": rejected,
        }
    )


async def _read_page(data: ReadPage, ctx: ToolContext) -> ToolResult:
    _, material, path = _source(ctx, data.material_version_id, owner=False)
    if Path(material["name"]).suffix.casefold() != ".pdf":
        raise ValueError("Select a registered PDF file")
    pages = await asyncio.to_thread(pdf_pages, path)
    if data.page > len(pages):
        raise ValueError("Page number is outside the registered PDF")
    page = pages[data.page - 1]
    if data.offset > len(page):
        raise ValueError("Offset is outside the requested page")
    end = min(data.offset + 8000, len(page))
    response = {
        "material_version_id": data.material_version_id,
        "page": data.page,
        "page_count": len(pages),
        "offset": data.offset,
        "next_offset": end if end < len(page) else None,
        "text": page[data.offset : end],
    }
    check_recordable_json(response)
    return ToolResult.text(json.dumps(response, ensure_ascii=False))


IMPORT_TABLE: ToolSpec[None] = ToolSpec(
    "import_measured_table",
    "Extract numeric cells using the confirmed mapping version.",
    _import,
    PermissionClass.WRITE_FS,
    args_model=TableInput,
)
VERIFY_PDF: ToolSpec[None] = ToolSpec(
    "verify_measured_pdf",
    "Verify measured PDF rows against the registered pages.",
    _import,
    PermissionClass.WRITE_FS,
    args_model=OwnerPDF,
)
RECORD_SCAN: ToolSpec[None] = ToolSpec(
    "record_measured_scan",
    "Record unlocated values from a PDF without extractable text.",
    _import,
    PermissionClass.WRITE_FS,
    args_model=OwnerScan,
)
PROPOSE_PDF = ToolSpec(
    "propose_measured_pdf",
    "Check each measured quantity and verbatim excerpt against the given PDF page. Verified rows enter the ledger for later attribution review.",
    _import,
    PermissionClass.WRITE_FS,
    args_model=ProposalBatch,
    target=lambda *_: TARGET,
)
READ_PAGE = ToolSpec(
    "read_measured_report_page",
    "Read a page from a registered PDF in this research line; follow next_offset for long pages.",
    _read_page,
    PermissionClass.READ_FS,
    args_model=ReadPage,
    target=lambda *_: READ_TARGET,
)
