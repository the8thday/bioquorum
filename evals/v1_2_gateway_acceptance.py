"""Check one authorized institutional source in a dedicated local acceptance project."""

import argparse
import asyncio
import json
from itertools import pairwise
from pathlib import Path
from typing import Literal, Self
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bioquorum.application import (
    institutional_sources,
    materials,
    program_record,
    programs,
    source_materials,
    workspace,
)
from bioquorum.application.controls import ResearchControls
from bioquorum.core.hashing import sha256_stream
from bioquorum.core.institution import Identifier


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Identifier
    expected: Literal["snapshot", "reference", "withdrawn"]


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Identifier
    source_project: Identifier
    sample: Identifier
    record: Identifier
    revisions: list[Revision] = Field(min_length=1, max_length=64)
    min_pages: int | None = Field(default=None, strict=True, ge=2, le=64)
    empty_sample: Identifier | None = None
    denied_sample: Identifier | None = None

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len({r.revision for r in self.revisions}) != len(self.revisions):
            raise ValueError("Duplicate revision")
        probes = [s for s in (self.sample, self.empty_sample, self.denied_sample) if s is not None]
        if len(set(probes)) != len(probes):
            raise ValueError("Probe samples must be distinct")
        return self


def _matches(meta: dict, expected: Revision) -> bool:
    if expected.expected == "withdrawn":
        return meta["status"] == "withdrawn" and meta["retention"] == "reference"
    return meta["status"] == "active" and meta["retention"] == expected.expected


def _check_bundle(bundle: Path, imported: list[dict]) -> bool:
    objects = {"objects/" + row["hash"] for row in imported if row["content_available"]}
    with ZipFile(bundle) as archive:
        if set(archive.namelist()) != objects | {"handoff.json", "records.json", "manifest.json"}:
            return False
        materials = json.loads(archive.read("handoff.json"))["materials"]
        if {r["id"] for r in materials} != {r["id"] for r in imported}:
            return False
        expected = {row["id"]: row for row in imported}
        for row in materials:
            original = expected[row["id"]]
            if any(
                row[key] != original[key] for key in ("hash", "content_available", "institution")
            ):
                return False
        for name in objects:
            with archive.open(name) as content:
                if sha256_stream(content) != name.removeprefix("objects/"):
                    return False
    return True


async def run(c: ResearchControls, plan: Plan, mode: Literal["fixture", "gateway"]) -> dict:
    checks: dict[str, str] = dict.fromkeys(
        (
            "acceptance_project",
            "source_configuration",
            "selected_records",
            "pagination",
            "empty_lookup",
            "expected_denial",
            "import_revisions",
            "repeat_import",
            "material_history",
            "correction",
            "withdrawal",
            "reference_only",
            "local_export",
            "institutional_revocation",
            "recipient_approval",
        ),
        "not_tested",
    )
    report = {
        "requested_mode": mode,
        "observed_mode": None,
        "source_kind": None,
        "checks": checks,
        "institutional_signoff": "pending",
    }
    title = f"Institutional source acceptance ({mode})"
    stage = "acceptance_project"
    try:
        if c.store.list_sessions(c.ws.project_id) or any(
            line["name"] != title for line in programs.list_programs(c)
        ):
            checks[stage] = "failed"
            return report
        checks[stage] = "passed"
        stage = "source_configuration"
        sources = institutional_sources.sources(c)
        selected = next((row for row in sources if row["source_id"] == plan.source), None)
        if selected is None:
            checks[stage] = "failed"
            return report
        report.update(observed_mode=selected["mode"], source_kind=selected["source_kind"])
        if selected["mode"] != mode:
            checks[stage] = "failed"
            return report
        checks[stage] = "passed"
        instance = selected["source_instance"]

        async def search(sample: str) -> dict:
            return await institutional_sources.search(
                c, plan.source, plan.source_project, sample, expected_source_instance=instance
            )

        if plan.denied_sample:
            stage = "expected_denial"
            probe = await search(plan.denied_sample)
            if probe["status"] != "denied" or probe["records"]:
                checks[stage] = "failed"
                return report
            checks[stage] = "passed"
        if plan.empty_sample:
            stage = "empty_lookup"
            probe = await search(plan.empty_sample)
            checks[stage] = (
                "passed" if probe["status"] == "complete" and not probe["records"] else "failed"
            )

        stage = "selected_records"
        catalog = await search(plan.sample)
        if catalog["status"] != "complete":
            checks[stage] = "failed"
            return report
        if plan.min_pages:
            checks["pagination"] = "passed" if catalog["pages"] >= plan.min_pages else "failed"
        rows = {r["revision"]: r for r in catalog["records"] if r["record_id"] == plan.record}
        sequence = 0
        for expected in plan.revisions:
            row = rows.get(expected.revision)
            if row is None or not _matches(row, expected) or row["revision_seq"] <= sequence:
                checks[stage] = "failed"
                return report
            sequence = row["revision_seq"]
        checks[stage] = "passed"

        stage = "import_revisions"
        pid = (await programs.create(c, title))["id"]

        async def take(revision: Revision):
            return await source_materials.import_record(
                c,
                pid,
                plan.source,
                plan.source_project,
                plan.sample,
                plan.record,
                revision.revision,
                expected_source_instance=instance,
            )

        imported = []
        for expected in plan.revisions:
            row = await take(expected)
            metadata = row["institution"]
            available = expected.expected == "snapshot"
            if (
                not _matches(metadata, expected)
                or metadata["revision_seq"] != rows[expected.revision]["revision_seq"]
                or row["content_available"] != available
                or bool(row["hash"]) != available
                or bool(row["input_path"]) != available
            ):
                checks[stage] = "failed"
                return report
            imported.append(row)
        checks[stage] = "passed"
        stage = "repeat_import"
        for expected, row in zip(plan.revisions, imported, strict=True):
            if (await take(expected))["id"] != row["id"]:
                checks[stage] = "failed"
                return report
        checks[stage] = "passed"
        stage = "material_history"
        history = {r["id"]: r for r in materials.catalog(c, pid)}
        for previous, current in pairwise(imported):
            if previous["institution"]["status"] != "active":
                continue
            withdrawal = current["institution"]["status"] == "withdrawn"
            check = "withdrawal" if withdrawal else "correction"
            old = history[previous["id"]]
            new = history[current["id"]]
            valid = (
                old["material_id"] == new["material_id"]
                and new["version"] == old["version"] + 1
                and old["status"] == ("withdrawn" if withdrawal else "superseded")
                and (not withdrawal or new["status"] == "withdrawn")
            )
            if checks[check] != "failed":
                checks[check] = "passed" if valid else "failed"
        checks[stage] = "passed" if set(history) == {r["id"] for r in imported} else "failed"
        if any(r.expected == "reference" for r in plan.revisions):
            checks["reference_only"] = "passed"

        stage = "local_export"
        bundle = await program_record.export(c, pid)
        checks[stage] = "passed" if _check_bundle(bundle, imported) else "failed"
    except Exception:
        # Neither source records nor exception messages may enter the shareable report.
        checks[stage] = "failed"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True, help="Dedicated local project root")
    parser.add_argument("--plan", type=Path, required=True, help="Private acceptance plan JSON")
    parser.add_argument("--mode", choices=["fixture", "gateway"], default="fixture")
    args = parser.parse_args()
    try:
        plan = Plan.model_validate_json(args.plan.read_bytes())
        if workspace.find_root(args.project) != args.project.resolve():
            raise ValueError("Expected the exact project root")
        project = workspace.load(args.project)
        report = asyncio.run(run(ResearchControls(project), plan, args.mode))
    except Exception:
        print(json.dumps({"status": "invalid_setup", "institutional_signoff": "pending"}))
        return 2
    print(json.dumps(report, indent=2))
    return int("failed" in report["checks"].values())


if __name__ == "__main__":
    raise SystemExit(main())
