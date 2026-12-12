"""Import a freshly read, source-authorized revision into a research line."""

import re
from io import BytesIO
from pathlib import Path

from pydantic import BaseModel

from bioquorum.application import institutional_sources, materials
from bioquorum.application.controls import ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, DataKind, PermissionClass
from bioquorum.core.hashing import sha256_bytes
from bioquorum.core.ids import new_id
from bioquorum.core.institution import SourceMetadata, SourceSnapshot
from bioquorum.policy.secrets import check_recordable_stream
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import materials as stored
from bioquorum.storage import programs as projected
from bioquorum.tools import ToolContext, ToolResult, ToolSpec


async def import_record(
    controls: ResearchControls,
    program_id: str,
    source_id: str,
    source_project_id: str,
    sample_id: str,
    record_id: str,
    revision: str | None = None,
    *,
    expected_source_instance: str | None = None,
) -> dict:
    if controls.demo:
        raise ValueError("Open a research project to import source materials")
    controls.ensure_idle()
    if projected.show(controls.store.db, controls.ws.project_id, program_id)["status"] != "active":
        raise ValueError("An active research line is required to import a source revision")
    snapshot = await institutional_sources.read_snapshot(
        controls,
        source_id,
        source_project_id,
        sample_id,
        record_id,
        revision,
        expected_source_instance=expected_source_instance,
    )
    if expected_source_instance and snapshot.source_instance != expected_source_instance:
        raise ValueError("The selected source instance has changed")
    return await _retain(controls, program_id, snapshot)


class _Import(BaseModel):
    program_id: str


def _known(rows: list[dict], meta: SourceMetadata, digest: str | None) -> str | None:
    for row in rows:
        source = row["institution"]
        if source["revision"] == meta.revision or source["revision_seq"] == meta.revision_seq:
            if source != meta.model_dump(mode="json") or row["hash"] != digest:
                raise ValueError(
                    "The source reused a revision with conflicting content or metadata"
                )
            return row["id"]
    return None


async def _retain(controls: ResearchControls, program_id: str, snapshot: SourceSnapshot) -> dict:
    """Keep source bytes out of invoke arguments, audit events and tool results."""
    meta = SourceMetadata.model_validate(snapshot.model_dump())
    check_recordable_json(meta.model_dump(mode="json"))
    raw = snapshot.content
    digest = sha256_bytes(raw) if raw is not None else None

    async def retain(args: _Import, ctx: ToolContext[None]) -> ToolResult:
        if not ctx.project_id or ctx.actor is not Actor.USER:
            raise ValueError("Only a researcher can import source materials")
        institutional_sources.require_retention(controls, meta)
        rows = stored.source_versions(ctx.store.db, ctx.project_id, args.program_id, meta)
        if existing := _known(rows, meta, digest):
            return ToolResult.text(existing)
        prev = rows[-1] if rows else None
        if prev and meta.revision_seq <= prev["institution"]["revision_seq"]:
            raise ValueError("An older unknown source revision cannot replace the current version")
        # Source metadata checks and the source read precede all storage of permitted bytes.
        impacted = materials._affected_claims(controls, args.program_id, prev["id"]) if prev else ()
        path: Path | None = None
        ref = None
        if raw is not None:
            check_recordable_stream(BytesIO(raw))
            ref = ctx.require_cas().put_bytes(raw, kind=DataKind.FILE)
            ctx.require_cas().verified_path(ref.content_hash)
            extension = Path(meta.filename or "").suffix.lower()
            if not re.fullmatch(r"\.[a-z0-9]{1,12}", extension):
                extension = ""
            path = ctx.workdir / ("institution-" + new_id() + extension)
            with path.open("xb") as out:
                try:
                    out.write(raw)
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
        previous = prev["id"] if prev else None
        try:
            change = ev.InstitutionalRevisionImported(
                project_id=ctx.project_id,
                program_id=args.program_id,
                classification=meta.classification,
                metadata=meta,
                prior_version_id=previous,
                ref=ref,
                input_path=path.name if path else None,
            )
            changes: list[ev.EventPayload] = [change]
            if previous:
                changes.extend(
                    ev.ClaimReviewFlagged(
                        project_id=ctx.project_id,
                        program_id=args.program_id,
                        material_version_id=previous,
                        claim_id=claim,
                    )
                    for claim in impacted
                )
            event = ctx.store.append_chain(
                changes, session_id=None, actor=ctx.actor, causation_id=ctx.requested_event_id
            )[0]
        except BaseException:
            if path:
                path.unlink(missing_ok=True)
            raise
        return ToolResult.text(event.id)

    tool = ToolSpec[None](
        "import_institutional_revision",
        "Import a selected authorized source revision.",
        retain,
        PermissionClass.WRITE_FS,
        args_model=_Import,
    )
    try:
        vid = await invoke_project(controls, tool, {"program_id": program_id})
    except ValueError as exc:
        if "current source version changed" not in str(exc):
            raise
        # A competing writer may have committed exactly the same revision first.
        rows = stored.source_versions(controls.store.db, controls.ws.project_id, program_id, meta)
        existing = _known(rows, meta, digest)
        if not existing:
            raise
        vid = existing
    return stored.version(controls.store.db, controls.ws.project_id, program_id, vid)
