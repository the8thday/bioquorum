"""Read a fixed institutional JSON gateway with explicit page and retention contracts."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Literal, Self
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_text
from bioquorum.core.institution import Identifier, SourceKind, SourceMetadata, SourceSnapshot
from bioquorum.policy.classification import allows
from bioquorum.policy.secrets import SecretError, require_recordable, resolve_secret

MAX_PAGE = 1024 * 1024
MAX_PAGES = 64
MAX_RECORDS = 2048


class SourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: SourceKind
    mode: Literal["fixture", "gateway"]
    classification: Classification
    clearance: Classification
    projects: list[Identifier] = Field(min_length=1, max_length=200)
    endpoint: str | None = None
    credential: str | None = Field(default=None, pattern=r"^env:[A-Z_][A-Z_0-9]{0,127}$")

    @property
    def instance(self) -> str:
        return sha256_text(self.endpoint) if self.endpoint else f"fixture:v1:{self.kind}"

    @model_validator(mode="after")
    def destination(self) -> Self:
        if not allows(self.classification, self.clearance):
            raise ValueError("The gateway clearance must cover its source classification")
        if self.mode == "gateway":
            u = urlsplit(self.endpoint or "")
            if (
                u.scheme != "https"
                or not u.hostname
                or u.username is not None
                or u.password is not None
                or u.query
                or u.fragment
                or "\\" in u.netloc
                or not self.credential
            ):
                raise ValueError("Provide an exact HTTPS endpoint and an environment credential")
        elif self.endpoint or self.credential:
            raise ValueError("Fixture sources do not take credentials or destinations")
        return self


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: Identifier | None = None
    source_project_id: Identifier
    sample_id: Identifier | None = None


class Selection(Query):
    record_id: Identifier
    revision: Identifier | None = None

    @model_validator(mode="after")
    def selected_sample(self) -> Self:
        if self.sample_id is None:
            raise ValueError("A selected record needs its stable sample identifier")
        return self


class ReadResult(BaseModel):
    status: Literal["complete", "partial", "denied", "unavailable"]
    reason: str = ""
    pages: int = 0
    records: list[SourceMetadata] = Field(default_factory=list)


class AccessDeniedError(Exception):
    pass


PageReader = Callable[[dict[str, str]], Awaitable[dict]]


def fixture_reader(rows: list[dict]) -> PageReader:
    async def read(params: dict[str, str]) -> dict:
        selected = [
            row
            for row in rows
            if all(
                row.get(k) == v
                for k, v in params.items()
                if k in ("source_project_id", "sample_id", "record_id", "revision")
            )
        ]
        if "record_id" in params and "revision" not in params and selected:
            selected = [max(selected, key=lambda r: r["revision_seq"])]
        index = int(params.get("cursor", 0))
        result = selected[index : index + 1]
        if params["view"] == "metadata":
            result = [
                {k: v for k, v in row.items() if k not in ("text", "filename")} for row in result
            ]
        cursor = str(index + 1) if index + 1 < len(selected) else None
        return {"records": result, "complete": True, "next_cursor": cursor}

    return read


def gateway_reader(config: SourceConfig, client: httpx2.AsyncClient) -> PageReader:
    async def read(params: dict[str, str]) -> dict:
        credential = resolve_secret(config.credential or "")
        async with client.stream(
            "GET",
            config.endpoint or "",
            params=params,
            headers={"Authorization": f"Bearer {credential}", "Accept": "application/json"},
            follow_redirects=False,
        ) as response:
            if response.status_code in (401, 403):
                raise AccessDeniedError
            if response.status_code != 200:
                raise ValueError("Gateway returned an unsuccessful status")
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(body) + len(chunk) > MAX_PAGE:
                    raise ValueError("Page size exceeded")
                body.extend(chunk)
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("Invalid gateway page")
        return payload

    return read


def _safe_row(
    alias: str, config: SourceConfig, row: dict, query: Query, *, include_content: bool
) -> SourceMetadata:
    if row.get("locator_export_allowed") is not True:
        raise AccessDeniedError
    projection = {
        k: row[k]
        for k in SourceMetadata.model_fields
        if k in row and k not in ("source_id", "source_kind", "source_instance", "filename")
    }
    if row.get("export_allowed") is False or row.get("status") == "withdrawn":
        projection["retention"] = "reference"
    if row.get("retention") not in ("reference", "snapshot"):
        raise ValueError("Missing retention grant")
    meta = SourceMetadata(
        source_id=alias, source_kind=config.kind, source_instance=config.instance, **projection
    )
    if (
        meta.source_project_id != query.source_project_id
        or (query.sample_id and meta.sample_id != query.sample_id)
        or not allows(meta.classification, config.classification)
    ):
        raise AccessDeniedError
    if isinstance(query, Selection) and (
        meta.record_id != query.record_id or (query.revision and meta.revision != query.revision)
    ):
        raise AccessDeniedError
    for value in meta.model_dump(mode="json").values():
        if isinstance(value, str):
            require_recordable(value)
    if not include_content:
        return meta
    fields = meta.model_dump()
    if meta.retention == "reference":
        return SourceSnapshot(**fields)
    name, content = row.get("filename"), row.get("text")
    if (
        not isinstance(name, str)
        or not isinstance(content, str)
        or len(content.encode()) > MAX_PAGE
    ):
        raise ValueError("Missing or oversized text snapshot")
    require_recordable(name)
    require_recordable(content)
    fields["filename"] = name
    return SourceSnapshot(**fields, content=content.encode())


async def _collect(
    alias: str,
    config: SourceConfig,
    query: Query,
    read: PageReader,
    *,
    include_content: bool = False,
) -> tuple[ReadResult, list[SourceSnapshot]]:
    """A complete empty page differs from interrupted, malformed or revoked access."""
    if query.source_project_id not in config.projects:
        raise ValueError("Project is outside the configured read scope")
    params = query.model_dump(exclude_none=True, exclude={"source_id"})
    params["view"] = "snapshot" if include_content else "metadata"
    records: list[SourceMetadata] = []
    snapshots: list[SourceSnapshot] = []
    seen: set[tuple[str, str]] = set()
    revisions: set[tuple[str, int]] = set()
    cursors: set[str] = set()
    pages = 0
    reason = "Page limit reached."
    deadline = time.monotonic() + 30
    for _ in range(MAX_PAGES):
        try:
            async with asyncio.timeout(deadline - time.monotonic()):
                page = await read(params)
            rows, cursor, complete = page["records"], page["next_cursor"], page["complete"]
            if (
                type(complete) is not bool
                or not isinstance(rows, list)
                or len(rows) + len(records) > MAX_RECORDS
            ):
                raise ValueError
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError
                meta = _safe_row(alias, config, row, query, include_content=include_content)
                key = (meta.record_id, meta.revision)
                position = (meta.record_id, meta.revision_seq)
                if key in seen or position in revisions:
                    raise ValueError
                seen.add(key)
                revisions.add(position)
                records.append(meta)
                if isinstance(meta, SourceSnapshot):
                    snapshots.append(meta)
            pages += 1
            if not complete:
                reason = "The source declared this response incomplete."
                break
            if cursor is None:
                return ReadResult(status="complete", pages=pages, records=records), snapshots
            if not isinstance(cursor, str) or not (0 < len(cursor) <= 512) or cursor in cursors:
                raise ValueError
            cursors.add(cursor)
            params["cursor"] = cursor
        except AccessDeniedError:
            return ReadResult(
                status="denied",
                pages=pages,
                reason="Access denied or response outside the permitted scope.",
            ), []
        except SecretError:
            reason = "The configured runtime credential is unavailable."
            break
        except (httpx2.TimeoutException, TimeoutError):
            reason = "The gateway timed out."
            break
        except (ValueError, KeyError, TypeError, httpx2.HTTPError, ValidationError):
            reason = "Invalid, incomplete or unavailable gateway response."
            break
    return ReadResult(
        status="partial" if records or pages else "unavailable",
        pages=pages,
        records=records,
        reason=reason,
    ), []


async def read_pages(
    alias: str, config: SourceConfig, query: Query, read: PageReader
) -> tuple[ReadResult, list[SourceSnapshot]]:
    """Request bytes only after permitted portable locator metadata authorizes an exact revision."""
    report, _ = await _collect(alias, config, query, read)
    if not isinstance(query, Selection) or report.status != "complete" or len(report.records) != 1:
        return report, []
    meta = report.records[0]
    if meta.retention == "reference":
        return report, [SourceSnapshot(**meta.model_dump())]
    pinned = query.model_copy(update={"revision": meta.revision})
    body, selected = await _collect(alias, config, pinned, read, include_content=True)
    body.pages += report.pages
    if body.status == "complete" and (
        len(selected) != 1
        or selected[0].model_dump(exclude={"filename"}) != meta.model_dump(exclude={"filename"})
    ):
        return ReadResult(
            status="unavailable",
            pages=body.pages,
            reason="Source revision or receipt permission changed during retrieval.",
        ), []
    return body, selected
