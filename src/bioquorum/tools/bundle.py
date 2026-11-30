"""Export a scoped, portable research record via the audited tool surface."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from bioquorum import __version__
from bioquorum.core import events as ev
from bioquorum.core.bundle_v1 import ManifestV1, PortableRun
from bioquorum.core.coverage import coverage_view
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.hashing import canonical_json, env_lock_hash, sha256_file
from bioquorum.core.ids import new_id
from bioquorum.core.messages import Message, TextPart
from bioquorum.core.refs import DataRef, QuoteRef
from bioquorum.core.review_record import answer_reviews
from bioquorum.core.verification import EnvironmentLockKind
from bioquorum.policy.secrets import (
    display_path,
    download_text,
    recorded_args,
    redact,
    require_recordable,
)
from bioquorum.provenance.bundle_credentials import check_bundle_credentials
from bioquorum.provenance.manifest import build_manifest
from bioquorum.provenance.methods import methods_draft
from bioquorum.runtime.values import PRELUDE
from bioquorum.tools.builtin.packages import PROJECT_ENV_DIR, PROJECT_LOCK_FILE
from bioquorum.tools.context import ToolContext
from bioquorum.tools.replay import (
    NoArguments,
    dependency_chain,
    external_inputs,
    recorded_inputs,
    recorded_writes,
)
from bioquorum.tools.spec import ToolResult, ToolSpec

SHELL = """#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
"${PYTHON:-python3}" run.py --verify-only
if [ "${1:-}" = "--verify-only" ]; then
    exit 0
fi
"""
PIXI_COMMAND = 'exec pixi run --locked --manifest-path env/pixi.toml python "$PWD/run.py" "$@"\n'
LOCAL_COMMAND = 'exec "${PYTHON:-python3}" run.py "$@"\n'


def _event_row(event: ev.Event) -> dict | None:
    payload = event.parsed()
    if isinstance(payload, ev.AssistantMessage | ev.UserMessage):
        # Provider reasoning, tool arguments and raw payloads are excluded.
        if isinstance(payload, ev.AssistantMessage) and payload.message.tool_calls():
            return None
        clean = Message(
            role=payload.message.role, parts=[TextPart(text=redact(payload.message.text()))]
        )
        changes: dict[str, object] = {"message": clean}
        if isinstance(payload, ev.AssistantMessage):
            changes["provider_raw"] = None
        payload = payload.model_copy(update=changes)
    elif not isinstance(
        payload,
        ev.SessionCreated
        | ev.SessionForked
        | ev.PlanProposed
        | ev.PlanApproved
        | ev.ClaimExtracted
        | ev.ClaimStatusChanged
        | ev.ReviewStarted
        | ev.ReviewFinished
        | ev.ReviewFinding
        | ev.RerunFinished
        | ev.ReplicationFinished
        | ev.LiteratureFinished
        | ev.ComputeJobAttached
        | ev.LineageObserved,
    ):
        return None
    return {
        "id": event.id,
        "session_id": event.session_id,
        "type": event.type,
        "causation_id": event.causation_id,
        "actor": event.actor.value,
        "timestamp": event.ts.isoformat(),
        "payload": payload.model_dump(mode="json"),
    }


@dataclass(frozen=True)
class SessionBundle:
    project_name: str
    event_log: Sequence[ev.Event]
    evidence_sources: Mapping[str, str]
    answer_quotes: Sequence[QuoteRef]
    program_members: frozenset[str] | None

    def write(self, ctx: ToolContext | ToolContext[None], directory: Path) -> ev.BundleExported:
        """Write the captured session under its audited session or enclosing program command."""
        event_log = self.event_log
        program_members = self.program_members
        evidence_sources = self.evidence_sources
        answer_quotes = self.answer_quotes
        manifest = build_manifest(
            event_log,
            project_name=self.project_name,
            classification=ctx.classification,
            tool_version=__version__,
        )
        ends: dict[str, ev.RunFinished] = {}
        starts: dict[str, ev.RunStarted] = {}
        reviews = answer_reviews(event_log)
        claims = [c for review in reviews.values() for c in review.claims]
        quotes = [
            *answer_quotes,
            *(ref for c in claims for ref in c.refs if isinstance(ref, QuoteRef)),
        ]
        referenced = {ref.call_id for ref in quotes}
        limitations: list[dict] = [
            {"answer_id": answer, "review_id": review.review_id, "reason": reason}
            for answer, review in reviews.items()
            for reason in review.limitations
        ]
        if program_members is not None and any(
            e.type == "session_forked" and e.payload["parent_session_id"] not in program_members
            for e in event_log
        ):
            limitations.append(
                {
                    "reason": "Ancestor outside the exported research line; its record and evidence were excluded"
                }
            )
        sources = {call: redact(text) for call, text in evidence_sources.items()}
        for event in event_log:
            payload = event.parsed()
            if isinstance(payload, ev.RunStarted):
                starts[payload.run_id] = payload
            elif isinstance(payload, ev.RunFinished):
                ends[payload.run_id] = payload
            elif isinstance(payload, ev.ToolCallFinished):
                if payload.tool == "download_file" and payload.call_id in sources:
                    sources[payload.call_id] = download_text(sources[payload.call_id])
                if payload.call_id in sources and payload.result.empty_result():
                    limitations.append(
                        {
                            "call_id": payload.call_id,
                            "tool": payload.tool,
                            "reason": "No items returned",
                        }
                    )
                if payload.result.is_error:
                    limitations.append(
                        {
                            "tool": payload.tool,
                            "call_id": payload.call_id,
                            "reason": "Tool returned an error",
                        }
                    )
                if (
                    payload.tool in ("read_file", "list_files")
                    and payload.call_id not in referenced
                ):
                    sources.pop(payload.call_id, None)
                elif payload.tool in ("read_file", "list_files") and payload.call_id in sources:
                    header, sep, body = sources[payload.call_id].partition("\n")
                    prefix = "path: " if header.startswith("path: ") else ""
                    sources[payload.call_id] = (
                        prefix + display_path(header.removeprefix(prefix), ctx.workdir) + sep + body
                    )
            elif isinstance(payload, ev.LiteratureFinished) and (
                payload.outcome != "completed" or not payload.sources
            ):
                limitations.append(
                    {
                        "task_id": payload.task_id,
                        "reason": "Literature lookup yielded no verified excerpt",
                    }
                )
            elif isinstance(payload, ev.ErrorOccurred) and payload.where == "review":
                limitations.append({"event_id": event.id, "reason": "A review reported an error"})
            elif isinstance(payload, ev.ToolCallFailed):
                limitations.append(
                    {"tool": payload.tool, "call_id": payload.call_id, "reason": "Tool failed"}
                )
        for ref in quotes:
            if (
                ref.call_id not in sources
                or redact(ref.quote) != ref.quote
                or (
                    sources[ref.call_id] != evidence_sources[ref.call_id]
                    and " ".join(ref.quote.split()) not in " ".join(sources[ref.call_id].split())
                )
            ):
                raise ValueError("A bound quote cannot be exported safely with its source")
        for run_id in starts.keys() - ends.keys():
            limitations.append({"run_id": run_id, "reason": "Run has no successful completion"})
        selected = []
        records = []
        blobs: dict[str, DataRef] = {}
        bundle_id = new_id()
        cas = ctx.require_cas()
        for event in event_log:
            if event.type == ev.ComputeJobAttached.event_type:
                attachment = ev.ComputeJobAttached.model_validate(event.payload)
                for digest in attachment.spec.inputs.values():
                    source_path = cas.verified_path(digest)
                    blobs[digest] = DataRef(
                        uri=cas.uri(digest), content_hash=digest, size=source_path.stat().st_size
                    )
                limitations.append(
                    {
                        "job_id": attachment.job_id,
                        "reason": "External structure prediction. GPU replay and numerical tolerance were not tested by this session bundle.",
                    }
                )
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix="bq-export-", dir=directory) as tmp:
            root = Path(tmp)
            draft = root / "bundle"
            draft.mkdir()

            def write(name: str, content: bytes) -> None:
                dest = draft / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)

            writes = recorded_writes(event_log)
            accepted: set[str] = set()
            for run in manifest.runs:
                start = starts[run.run_id]
                end = ends.get(run.run_id)
                if not end or run.language not in ("python", "r"):
                    limitations.append(
                        {"run_id": run.run_id, "reason": "Run unavailable for portable replay"}
                    )
                    continue
                try:
                    chain = dependency_chain(event_log, start)
                    if not {p.run_id for p in chain[:-1]}.issubset(accepted):
                        raise ValueError("Incomplete replay dependency")
                    inputs = external_inputs(chain, writes)
                except ValueError:
                    limitations.append(
                        {"run_id": run.run_id, "reason": "Incomplete replay chain or inputs"}
                    )
                    continue
                # The archive carries content-addressed objects; legacy refs can have file URIs.
                run = run.model_copy(
                    update={
                        "inputs": [
                            r.model_copy(update={"uri": cas.uri(r.content_hash)})
                            for r in run.inputs
                        ],
                        "outputs": [
                            r.model_copy(update={"uri": cas.uri(r.content_hash)})
                            for r in run.outputs
                        ],
                    }
                )
                require_recordable(start.code)
                for value in run.values:
                    for field in (value.name, value.value, value.unit, value.desc):
                        if isinstance(field, str):
                            require_recordable(field)
                selected.append(run)
                accepted.add(run.run_id)
                write(run.code_path, start.code.encode())
                for ref in [
                    *inputs.values(),
                    *start.inputs,
                    *run.outputs,
                    *([end.stdout_ref] if end.stdout_ref else []),
                ]:
                    blobs[ref.content_hash] = ref
                for digest in writes.get(start.run_id, {}).values():
                    if digest not in blobs:
                        blobs[digest] = DataRef(
                            uri=cas.uri(digest),
                            content_hash=digest,
                            size=cas.path(digest).stat().st_size,
                        )
                records.append(
                    PortableRun(
                        run_id=start.run_id,
                        inputs={path: ref.content_hash for path, ref in inputs.items()},
                        kernel_group=start.kernel_id,
                        cell_inputs={
                            name: ref.content_hash for name, ref in recorded_inputs([start]).items()
                        },
                        written_files=writes.get(start.run_id, {}),
                        stdout_sha256=end.stdout_ref.content_hash if end.stdout_ref else None,
                        environment=start.environment,
                        synthetic=start.synthetic,
                        preceding_runs=[p.run_id for p in chain[:-1]],
                    )
                )
            ledgers = {
                e.id: ledger
                for i, e in enumerate(event_log)
                if isinstance(p := e.parsed(), ev.AssistantMessage)
                and not p.message.tool_calls()
                and (ledger := coverage_view(event_log[:i])) is not None
            }
            if ledgers:
                for ledger in ledgers.values():
                    for query in ledger["queries"]:
                        query["scope"] = recorded_args(query["tool"], query["scope"], ctx.workdir)
                        if query["reason"]:
                            query["reason"] = download_text(query["reason"]).replace(
                                str(ctx.workdir), "."
                            )
                write("review/coverage.json", canonical_json(ledgers))
            if (
                program_members is None
                and not selected
                and not any(e.type == "compute_job_attached" for e in event_log)
                and not sources
                and not limitations
                and not claims
                and not ledgers
            ):
                raise ValueError("The session has no exportable runs or retrieved evidence")

            lock_files: dict[EnvironmentLockKind, tuple[str, bytes]] = {}
            candidates: dict[EnvironmentLockKind, Path] = {
                "pixi": ctx.workdir / "pixi.lock",
                "uv": ctx.workdir / PROJECT_ENV_DIR / PROJECT_LOCK_FILE,
            }
            if any(run.env_lock_hash for run in selected):
                for kind, candidate in candidates.items():
                    try:
                        data = candidate.read_bytes()
                    except OSError:
                        continue
                    lock_files[kind] = (env_lock_hash(data), data)
            included = set()
            updated_records = []
            for run, record in zip(selected, records, strict=True):
                kind = starts[run.run_id].env_lock_kind
                digest = run.env_lock_hash
                if digest is not None and kind is None:
                    # Earlier run events stored the digest alone. Infer only from a unique match.
                    matches = [k for k, (sha, _) in lock_files.items() if sha == digest]
                    kind = matches[0] if len(matches) == 1 else "unknown"
                lock_path = None
                if kind in lock_files and lock_files[kind][0] == digest:
                    lock_path = "env/" + candidates[kind].name
                    if kind not in included:
                        write(lock_path, lock_files[kind][1])
                        included.add(kind)
                if digest and lock_path is None:
                    limitations.append(
                        {
                            "run_id": run.run_id,
                            "reason": "The recorded environment snapshot is unavailable",
                        }
                    )
                updated_records.append(
                    record.model_copy(update={"lock_kind": kind, "lock_path": lock_path})
                )
            records = updated_records
            pixi_config = ctx.workdir / "pixi.toml"
            if "pixi" in included:
                if pixi_config.is_file():
                    write("env/pixi.toml", pixi_config.read_bytes())
                else:
                    limitations.append({"reason": "The project pixi manifest is unavailable"})
            # The launcher's default must reflect every included run, including unlocked runs.
            paths = {record.lock_path for record in records}
            pixi = "env/pixi.lock" if paths == {"env/pixi.lock"} and pixi_config.is_file() else None
            requirements = "env/requirements.lock" if "uv" in included else None

            copied_artifacts = []
            for index, artifact in enumerate(manifest.artifacts):
                path = cas.path(artifact.content_hash)
                if not path.is_file() or sha256_file(path) != artifact.content_hash:
                    limitations.append(
                        {
                            "artifact": artifact.content_hash,
                            "reason": "Artifact missing or checksum mismatch",
                        }
                    )
                    continue
                internal = f"artifacts/{index:04d}-{artifact.content_hash}"
                write(internal, path.read_bytes())
                copied_artifacts.append(artifact.model_copy(update={"path": internal}))
            write("review/claims.json", canonical_json([c.model_dump(mode="json") for c in claims]))
            write("review/limitations.json", canonical_json(limitations))
            write("review/sources.json", canonical_json(sources))
            write("Methods.md", methods_draft(event_log, selected, records, sources).encode())
            rows = (_event_row(event) for event in event_log)
            write(
                "conversation.jsonl",
                b"".join(canonical_json(row) + b"\n" for row in rows if row is not None),
            )
            write("values.py", PRELUDE.encode())
            if any(run.language == "r" for run in selected):
                from bioquorum.runtime.r_environment import R_INVENTORY

                write("values.R", files("bioquorum.runtime").joinpath("r_prelude.R").read_bytes())
                write("inventory.R", R_INVENTORY.encode())
            runner = files("bioquorum.runtime").joinpath("portable_runner.py").read_bytes()
            write("run.py", runner)
            write("rerun.sh", (SHELL + (PIXI_COMMAND if pixi else LOCAL_COMMAND)).encode())
            (draft / "rerun.sh").chmod(0o755)
            overview = (
                "# BioQuorum research bundle\n\n"
                "Use `sh rerun.sh --verify-only` to check file integrity. `Methods.md` contains "
                "an editable draft generated from the research record.\n\n"
            )
            replay = (
                "Review the archived code before running it. For trusted public bundles, run "
                "`sh rerun.sh`. The locked route requires pixi; the unlocked route requires "
                "a Python interpreter with jupyter_client and ipykernel. Set `PYTHON` to select it, "
                "or use `sh rerun.sh --run ID` to compare a run with a separately prepared environment. "
                "Run records identify their snapshot and the runner compares actual kernel inventories.\n"
                if selected
                else "No computational runs are included. The archive supports integrity checks.\n"
            )
            write(
                "README.md",
                (
                    overview
                    + (
                        "See review/limitations.json for incomplete evidence or review.\n"
                        if limitations
                        else ""
                    )
                    + (
                        "The archived `env/requirements.lock` lists Python package versions for a prepared "
                        "interpreter. Run the comparison with that interpreter.\n"
                        if requirements
                        else ""
                    )
                    + replay
                    + "\nShare with authorized recipients.\n"
                ).encode(),
            )

            metadata = {
                p.relative_to(draft).as_posix(): sha256_file(p)
                for p in draft.rglob("*")
                if p.is_file()
            }
            for ref in blobs.values():
                path = cas.path(ref.content_hash)
                if sha256_file(path) != ref.content_hash:
                    raise ValueError("An exported data object failed its integrity check")
                metadata["objects/" + ref.content_hash] = ref.content_hash
            payload = manifest.model_dump(
                mode="json", exclude={"spec_version", "runs", "artifacts", "files"}
            )
            packed = ManifestV1(
                **payload,
                runs=selected,
                artifacts=copied_artifacts,
                files=metadata,
                run_records=records,
                pixi_lock_path=pixi,
                requirements_lock_path=requirements,
            )
            write("manifest.json", packed.model_dump_json(indent=2).encode())
            filename = f"{bundle_id}.zip"
            temp_zip = root / "record.zip"
            with ZipFile(temp_zip, "w", compression=ZIP_DEFLATED) as archive:
                for path in sorted(draft.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(draft).as_posix())
                for ref in blobs.values():
                    blob = cas.path(ref.content_hash)
                    archive.write(blob, "objects/" + ref.content_hash)
            check_bundle_credentials(temp_zip)
            os.chmod(temp_zip, 0o600)
            temp_zip.replace(directory / filename)
            manifest_hash = sha256_file(draft / "manifest.json")
        return ev.BundleExported(
            bundle_id=bundle_id,
            path=filename,
            manifest_hash=manifest_hash,
            run_ids=[r.run_id for r in selected],
            claim_ids=[c.claim_id for c in claims],
        )

    def tool(self) -> ToolSpec:
        async def handler(args: NoArguments, ctx: ToolContext) -> ToolResult:
            directory = ctx.require_cas().root.parent / "exports"
            exported = self.write(ctx, directory)
            try:
                ctx.store.append(
                    exported,
                    session_id=ctx.session_id,
                    actor=Actor.USER,
                    causation_id=ctx.requested_event_id,
                )
            except BaseException:
                (directory / exported.path).unlink(missing_ok=True)
                raise
            return ToolResult.text(exported.bundle_id)

        return ToolSpec(
            "export_research_bundle",
            "Export the selected session as a research package.",
            handler,
            PermissionClass.WRITE_FS,
            args_model=NoArguments,
            target=lambda *_: "research-bundle",
        )
