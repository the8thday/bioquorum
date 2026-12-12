"""Researcher-only sequence checks on one immutable construct and its deposited source."""

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from bioquorum.core.candidates import Label, normalize_regions
from bioquorum.core.enums import Actor, Classification, PermissionClass
from bioquorum.policy.classification import allows
from bioquorum.provenance.fasta import fasta_records
from bioquorum.storage import candidates
from bioquorum.tools.antibody import Scheme, check_sequences
from bioquorum.tools.context import ToolContext
from bioquorum.tools.spec import ToolResult, ToolSpec


class ConstructCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    construct_id: Label
    prior_revision: Label | None
    scheme: Scheme


def _fasta_record(path: Path, version: str, chains: dict[str, str]) -> tuple[dict, str | None]:
    """Preserve explicit ID mismatches. Unlabelled content must match uniquely in full."""
    rows = fasta_records(path, max_records=4096)
    selected: dict[str, str] = {}
    used: set[int] = set()
    schemes: set[str] = set()
    declared: set[str] = set()
    known = {s.casefold(): s for s in ("IMGT", "Kabat", "Chothia", "EU")}
    note = None
    for row in rows:
        fields = row["name"].split(maxsplit=1)
        if not fields:
            raise ValueError("Missing FASTA identifier")
        if not row["sequence"].isascii():
            raise ValueError("Invalid FASTA sequence")
        row["label"] = fields[0].casefold()
        row["sequence"] = row["sequence"].upper()
    for label, sequence in chains.items():
        matches = [row for row in rows if row["label"] == label.casefold()]
        if not matches:
            matches = [row for row in rows if row["sequence"] == sequence]
            note = "Different FASTA identifiers. Compared unique full sequence content only."
        if len(matches) != 1 or matches[0]["record"] in used:
            raise ValueError("Missing or ambiguous FASTA chain")
        row = matches[0]
        used.add(row["record"])
        selected[label] = row["sequence"]
        for field in row["name"].split()[1:]:
            key, sep, value = field.partition("=")
            if sep and key.casefold() == "scheme":
                if value.casefold() in known:
                    declared.add(label)
                    schemes.add(known[value.casefold()])
                else:
                    schemes.add("unknown")
    record = {"source": version, "chains": normalize_regions(selected)}
    if schemes:
        recognized = schemes - {"unknown"}
        if not recognized:
            record["scheme"] = "unknown"
        else:
            record["scheme"] = next(iter(recognized)) if len(recognized) == 1 else "mixed"
            if len(declared) < len(chains) or "unknown" in schemes:
                record["incomplete_numbering"] = True
    return record, note


def _source(ctx: ToolContext[None], project: str, construct: dict) -> tuple[list[dict], str | None]:
    version = construct.get("material_version_id")
    if not version:
        return [], "No source material version was registered for this construct."
    try:
        with ctx.store.db.connect() as conn:
            material = candidates.checked_material(conn, project, version)
        if not allows(Classification(material["classification"]), ctx.classification):
            return [], "The registered source exceeds the active clearance."
        if material["status"] != "active":
            return [], "The registered source was superseded. Review the original attribution."
        if Path(material["name"]).suffix.lower() not in {".fa", ".fas", ".fasta", ".faa"}:
            return [], "The registered source is not a protein FASTA file."
        path = ctx.require_cas().verified_path(material["hash"])
    except (LookupError, OSError, ValueError):
        return [], "The registered source is unavailable, withdrawn or failed integrity checks."
    try:
        record, note = _fasta_record(path, version, construct["chains"])
    except (OSError, ValueError):
        return [], "The FASTA could not be read or its chains could not be matched unambiguously."
    return [record], note


async def _check(args: ConstructCheck, ctx: ToolContext[None]) -> ToolResult:
    project = ctx.project_id
    if (
        not project
        or not ctx.requested_event_id
        or ctx.actor is not Actor.USER
        or ctx.session_id is not None
        or ctx.verification_run
    ):
        raise ValueError("Only the project researcher can check a registered construct")
    view = candidates.ledger(ctx.store.db, project)
    if args.prior_revision != view["revision"]:
        raise ValueError("Candidate ledger changed. Reload before checking.")
    construct = next((c for c in view["constructs"] if c["id"] == args.construct_id), None)
    if not construct:
        raise ValueError("Select a registered construct in this project")
    records, note = _source(ctx, project, construct)
    result = check_sequences(
        chains=construct["chains"],
        variable_regions=construct["variable_regions"],
        scheme=args.scheme,
        records=records,
    )
    if candidates.revision(ctx.store.db, project) != args.prior_revision:
        raise ValueError("Candidate ledger changed. Reload before checking.")
    result.update(
        revision=view["revision"],
        construct_id=args.construct_id,
        sequence_hash=construct["sequence_hash"],
        material_version_id=construct.get("material_version_id"),
        source_note=note,
    )
    return ToolResult.text(json.dumps(result))


CHECK_CONSTRUCT = ToolSpec[None](
    "check_construct",
    "Check the registered chain sequences of one construct against its source material.",
    _check,
    PermissionClass.READ_FS,
    args_model=ConstructCheck,
)
