"""Rehearse the institutional study using packaged sources and actual isolated Python kernels."""

import argparse
import asyncio
import json
import shutil
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import httpx2
from v02_demo import DemoClient

from bioquorum.application import (
    institutional_sources,
    materials,
    program_lineage,
    program_record,
    programs,
    research,
    settings,
    source_materials,
    workspace,
)
from bioquorum.application.controls import ResearchControls
from bioquorum.core import events as ev
from bioquorum.core.enums import Classification, ModelRole
from bioquorum.core.hashing import sha256_bytes, sha256_file
from bioquorum.models.config import ModelsConfig
from bioquorum.models.routing import Router
from bioquorum.policy.classification import PolicyViolation
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.storage.rebuild import rebuild, snapshot
from bioquorum.tools.invoke import invoke
from bioquorum.tools.public_sources import public_sources

CONFIG = Path(__file__).resolve().parents[1] / "examples/v1.2/bioquorum.toml"
STUDY = "STUDY-01"
RESTRICTED_TEXT = b"NEVER-PERSIST-ELN"


def check(condition: bool, detail: str) -> None:
    if not condition:
        raise ValueError(detail)


async def measure(c: ResearchControls, pid: str, material: dict, expected: float) -> dict:
    meta = material["institution"]
    name = material["input_path"]
    sid = c.new_session(f"{meta['sample_id']} {meta['revision']}")
    await programs.attach(c, pid, sid)
    code = (
        "import csv\n"
        f"with open({name!r}) as measurements:\n"
        "    row, = csv.DictReader(measurements)\n"
        f"assert row['sample_id'] == {meta['sample_id']!r}\n"
        "bq.value('concentration', float(row['concentration']), unit='ng/mL')"
    )
    answer = "The sample concentration was {{concentration}} ng/mL."
    client = DemoClient(
        c.store,
        [("python_execute", {"code": code, "input_files": [name]})],
        answer,
        [{"text": answer, "kind": "numeric"}],
    )
    turn = await research.execute(
        c.ws,
        c.store,
        sid,
        "Read the concentration of the selected sample.",
        client=client,
        permissions=lambda servers: workspace.default_permissions(c.ws, allow=[], servers=servers),
        max_steps=4,
    )
    await research.audit(c.ws, c.store, sid, client, answer_event_id=turn.answer_event_id)
    history = [e.parsed() for e in c.store.read(sid)]
    (run,) = [r for r in history if isinstance(r, ev.RunStarted)]
    (finish,) = [r for r in history if isinstance(r, ev.RunFinished)]
    (claim,) = [r for r in history if isinstance(r, ev.ClaimExtracted)]
    (value,) = finish.values
    check(run.isolation in {"seatbelt", "bwrap"}, "Expected an isolated, offline kernel")
    check(
        bool(claim.refs) and value.value == expected and value.unit == meta["unit"],
        "The evidence-bound value or unit differed from the selected source",
    )
    check([r.content_hash for r in run.inputs] == [material["hash"]], "Source hash mismatch")
    return dict(
        session_id=sid,
        run_id=run.run_id,
        claim_id=claim.claim_id,
        value=value.value,
        unit=value.unit,
        isolation=run.isolation,
        material_version=material["id"],
        input_sha256=material["hash"],
    )


def check_impact(c, pid, material, measurement, decision=None):
    impact = program_lineage.downstream(c, pid, material["id"])
    check([row["id"] for row in impact["runs"]] == [measurement["run_id"]], "Wrong run scope")
    check([row["id"] for row in impact["claims"]] == [measurement["claim_id"]], "Wrong claim scope")
    check([row["value"] for row in impact["values"]] == [measurement["value"]], "Wrong value scope")
    expected = [decision["revision"]] if decision else []
    check([row["id"] for row in impact["decisions"]] == expected, "Wrong decision scope")


async def check_outbound(c, sid):
    def unexpected_http(request):
        raise AssertionError("A public search reached its HTTP transport")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(unexpected_http)) as http:
        spec = public_sources(http).get("search_papers")
        ctx = workspace.tool_context(c.ws, c.store, sid, PermissionPolicy())
        refusal = await invoke(spec, {"query": "synthetic study sample"}, ctx)
    check(refusal.is_error and "classification" in refusal.text().lower(), "Public search allowed")
    router = Router(
        ModelsConfig.from_dict(
            {
                "providers": {"openai": {"allowed_classifications": ["public"]}},
                "roles": {"worker": "openai:offline-placeholder"},
            }
        )
    )
    try:
        router.resolve(ModelRole.WORKER, c.ws.classification)
    except PolicyViolation:
        return
    raise ValueError("A public-only model was selected for internal data")


def verify_archive(archive: ZipFile):
    check(archive.testzip() is None, "Corrupt package")
    manifest = json.loads(archive.read("manifest.json"))["files"]
    check(set(manifest) == set(archive.namelist()) - {"manifest.json"}, "Unlisted archive member")
    for name, digest in manifest.items():
        data = archive.read(name)
        check(sha256_bytes(data) == digest, "Archive member hash mismatch")
        check(RESTRICTED_TEXT not in data, "Restricted content in a package member")
        if name.endswith(".zip"):
            with ZipFile(BytesIO(data)) as child:
                verify_archive(child)


async def run(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    check(root.is_dir() and not any(root.iterdir()), "Choose a new or empty project directory")
    workspace.init_project(
        root, name="Institutional fixture study", classification=Classification.INTERNAL
    )
    shutil.copyfile(CONFIG, root / workspace.CONFIG_FILE)

    def reopen():
        return ResearchControls(workspace.load(root, global_config=root / "absent-global.toml"))

    c = reopen()
    pid = (await programs.create(c, "Review concentrations after a source correction"))["id"]
    catalog = await institutional_sources.search(c, "labdb", STUDY)
    check(catalog["status"] == "complete" and catalog["pages"] == 2, "Truncated sample map")
    check(
        {m["sample_name"] for m in catalog["records"]} == {"Tube A"}
        and {m["sample_id"] for m in catalog["records"]} == {"S-001", "S-002"},
        "Samples merged",
    )
    empty = await institutional_sources.search(c, "labdb", STUDY, "ABSENT")
    check(empty["status"] == "complete" and not empty["records"], "Empty lookup was incomplete")

    async def take(alias, sample, record, revision):
        return await source_materials.import_record(c, pid, alias, STUDY, sample, record, revision)

    mapping = await take("labdb", "S-001", "MAP-001", "r1")
    ref = await take("eln", "S-001", "NOTE-001", "r1")
    baseline = await take("lims", "S-001", "M-001", "r1")
    other = await take("lims", "S-002", "M-002", "r1")
    check(
        {m["institution"]["sample_id"] for m in (mapping, ref, baseline)} == {"S-001"},
        "Could not join across the three sources",
    )
    a = await measure(c, pid, baseline, 8)
    b = await measure(c, pid, other, 5)
    pin = await program_record.save_decision(
        c, pid, "Repeat the first sample below 10 ng/mL.", [a["claim_id"]]
    )
    check(not pin["needs_review"], "New decision already marked for review")
    revised = await take("lims", "S-001", "M-001", "r2")
    for m in (baseline, revised):
        again = await take("lims", "S-001", "M-001", m["institution"]["revision"])
        check(again["id"] == m["id"], "Reading an existing revision changed identity")
    after_correction = program_record.handoff(c, pid)
    check(
        {p["id"] for p in after_correction["pending"]} == {a["claim_id"]},
        "Incorrect correction impact",
    )
    check_impact(c, pid, baseline, a, pin)
    check_impact(c, pid, other, b)
    updated = await measure(c, pid, revised, 12)
    tombstone = await take("lims", "S-001", "M-001", "r3")
    check(
        len({m["material_id"] for m in (baseline, revised, tombstone)}) == 1,
        "The withdrawal broke the revision chain",
    )
    await check_outbound(c, b["session_id"])
    edit = settings.save(
        reopen(),
        settings.SettingsEdit(
            revision=None, patch={"permissions": {"revoked": [["connector", "institution:lims"]]}}
        ),
    )
    try:
        await take("lims", "S-001", "M-001", "r1")
    except ValueError:
        pass
    else:
        raise ValueError("Revoked source permission still allowed import")
    c = reopen()
    settings.save(
        c, settings.SettingsEdit(revision=edit["revision"], patch={"permissions": {"revoked": []}})
    )
    check(
        (await take("lims", "S-001", "M-001", "r3"))["id"] == tombstone["id"],
        "Re-enabling permission lost the stored source identity",
    )
    before = snapshot(c.store.db)
    count = rebuild(c.store.db)
    check(snapshot(c.store.db) == before, "Rebuild changed a projection")
    handoff = program_record.handoff(c, pid)
    pending = {p["id"] for p in handoff["pending"]}
    check(pending == {a["claim_id"], updated["claim_id"]}, "Incorrect withdrawal or control impact")
    (decision,) = handoff["decisions"]
    check(
        decision["needs_review"]
        and decision["claims"] == pin["claims"]
        and decision["revision"] == pin["revision"],
        "The historical decision moved",
    )
    check_impact(c, pid, revised, updated)
    check_impact(c, pid, other, b)
    for m in (ref, tombstone):
        check(
            not m["content_available"] and not m.get("hash") and not m["input_path"],
            "Reference or withdrawal has a local copy",
        )
        try:
            materials.download(c, pid, m["id"])
        except ValueError:
            pass
        else:
            raise ValueError("Reference-only material was downloadable")
    check(len(handoff["materials"]) == 6, "Unexpected material count after retries")
    bundle = await program_record.export(c, pid)
    with ZipFile(bundle) as archive:
        verify_archive(archive)
        digests = json.loads(archive.read("manifest.json"))["files"]
        check(
            json.loads(archive.read("handoff.json"))["materials"] == handoff["materials"],
            "Exported material history differs",
        )
        objects = {n.removeprefix("objects/") for n in digests if n.startswith("objects/")}
        check(
            objects == {m["hash"] for m in (mapping, baseline, other, revised)},
            "Missing or excess snapshot",
        )
    for path in root.rglob("*"):
        if path.is_file():
            check(
                RESTRICTED_TEXT not in path.read_bytes(), "Restricted content found in the project"
            )
    return {
        "source_mode": "offline synthetic fixtures",
        "live_institutions_tested": 0,
        "program_id": pid,
        "sample_map_pages": catalog["pages"],
        "shared_sample_name": "Tube A",
        "samples": sorted(m["sample_id"] for m in catalog["records"]),
        "baseline": a,
        "control": b,
        "corrected": updated,
        "decision_revision": pin["revision"],
        "pinned_claim_revision": pin["claims"][0]["revision"],
        "pending_after_correction": [a["claim_id"]],
        "pending_after_withdrawal": sorted(pending),
        "material_versions": [
            {
                "source": m["source"],
                "id": m["id"],
                "status": m["status"],
                "content_available": m["content_available"],
            }
            for m in handoff["materials"]
        ],
        "rebuilt_events": count,
        "nested_sessions": len(handoff["sessions"]),
        "verified_snapshot_objects": len(objects),
        "bundle_sha256": sha256_file(bundle),
        "bundle_path": str(bundle.relative_to(root)),
        "checks": [
            "complete empty search",
            "idempotent historical import",
            "pinned decision preserved",
            "unrelated claim current",
            "revoked connector denied",
            "public search blocked before HTTP",
            "public-only model route denied",
            "projection rebuild identical",
            "restricted text absent from project and recursively inspected bundles",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", required=True, type=Path, help="A new or empty project directory"
    )
    args = parser.parse_args()
    result = asyncio.run(run(args.project.resolve()))
    summary = json.dumps(result, indent=2) + "\n"
    (args.project / "acceptance.json").write_text(summary, encoding="utf-8")
    print(summary, end="")
