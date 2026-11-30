"""Rehearse a prospective ranking and later LIMS correction without model/network calls."""

import argparse
import asyncio
import json
import shutil
from pathlib import Path
from zipfile import ZipFile

from v1_2_institutional import CONFIG, STUDY, check, check_impact, measure, verify_archive

from bioquorum.application import (
    hypotheses,
    program_lineage,
    program_record,
    programs,
    source_materials,
    workspace,
)
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_file
from bioquorum.core.hypotheses import HypothesisEdit
from bioquorum.storage.rebuild import rebuild


async def run(root: Path, output: Path) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    check(not any(root.iterdir()), "Choose a new or empty project directory")
    output.mkdir(parents=True, exist_ok=True)
    check(
        not (output / "program.zip").exists() and not (output / "revisions.json").exists(),
        "Choose an output directory without a previous rehearsal",
    )
    workspace.init_project(
        root, name="Frozen LIMS predictions", classification=Classification.INTERNAL
    )
    shutil.copyfile(CONFIG, root / workspace.CONFIG_FILE)
    c = ResearchControls(workspace.load(root, global_config=root / "absent-global.toml"))
    question = "Should the lab repeat S-001 because its recorded concentration is below the action threshold?"
    pid = (await programs.create(c, question))["id"]

    async def observed(sample, record, revision, expected):
        material = await source_materials.import_record(
            c, pid, "lims", STUDY, sample, record, revision
        )
        row = await measure(c, pid, material, expected)
        (event,) = c.store.read(row["session_id"], types=["run_finished"])
        meta = material["institution"]
        row.update(
            sample_id=meta["sample_id"],
            sample_name=meta["sample_name"],
            record_id=meta["record_id"],
            revision=meta["revision"],
            run_event_id=event.id,
        )
        return material["id"], event.id, row

    m1, r1, a = await observed("S-001", "M-001", "r1", 8)
    control_material, control_run, control = await observed("S-002", "M-002", "r1", 5)
    check(
        a["sample_name"] == control["sample_name"] and a["sample_id"] != control["sample_id"],
        "The same-name control must carry a distinct stable sample ID",
    )
    check_impact(c, pid, {"id": control_material}, control)
    decision = await program_record.save_decision(
        c, pid, "Repeat the first sample below 10 ng/mL.", [a["claim_id"]]
    )
    initial = hypotheses.index(c, pid)
    low = dict(
        key="stable_low",
        title="The low recorded value will persist at final quality review.",
        prediction="The final reported measurement remains below the action threshold.",
        support=[r1],
        counterevidence=[m1],
        strongest_counterargument="The current LIMS entry is preliminary.",
        missing_observation="A final quality-reviewed revision.",
        demote_if="The verified revision is above the threshold.",
    )
    provisional = dict(
        key="provisional",
        title="The preliminary classification will change during review.",
        prediction="A final version places this sample above the repeat threshold.",
        support=[m1],
        counterevidence=[r1],
        strongest_counterargument="The currently recorded measurement supports a repeat.",
        missing_observation="A later verified revision for the same stable sample identifier.",
        demote_if="The verified revision retains the below-threshold measurement.",
    )
    first = HypothesisEdit.model_validate(
        dict(
            question=question,
            decision_revision=decision["revision"],
            cutoff=initial["cutoff"],
            hypotheses=[low, provisional],
            reason="The direct measurement currently supports repeating the sample, subject to final quality review.",
            next_observation="Read the final LIMS revision for this sample.",
            max_rounds=2,
        )
    )
    series = await hypotheses.save(c, pid, first)
    prior = series["history"][0]
    m2, r2, b = await observed("S-001", "M-001", "r2", 12)
    later = hypotheses.index(c, pid)
    frozen = hypotheses.index(c, pid, cutoff=initial["cutoff"])
    check(
        not {m2, r2} & {e["id"] for e in frozen["evidence"]},
        "Future evidence appeared before the first ranking",
    )
    frozen_ids = {e["id"] for e in frozen["evidence"]}
    check(
        {control_material, control_run, m1, r1} <= frozen_ids,
        "The independent control and initial measurement must already be visible in the first round",
    )
    second = HypothesisEdit.model_validate(
        {
            **first.model_dump(),
            "cutoff": later["cutoff"],
            "prior_revision": prior["id"],
            "hypotheses": [
                dict(provisional, support=[m1, m2, r2]),
                dict(low, counterevidence=[m2, r2], status="withdrawn"),
            ],
            "revealed": [m2, r2],
            "reason": "The verified measurement reverses the repeat decision for this sample. The physical cause of the revision remains unknown.",
            "next_observation": "Obtain the quality reviewer's supporting records to investigate the correction.",
        }
    )
    series = await hypotheses.save(c, pid, second, series["id"])
    events = rebuild(c.store.db)
    check(hypotheses.index(c, pid)["records"] == [series], "Rebuild changed the ranking history")
    check(
        series["history"][0] == prior and series["history"][-1]["stop_reason"] == "round_limit",
        "Historical ranking or stopping state differed",
    )
    for material_id, measurement in ((m1, a), (control_material, control), (m2, b)):
        check(
            [v["id"] for v in program_lineage.upstream(c, pid, measurement["claim_id"])]
            == [material_id],
            "A measurement was attributed to a different material version",
        )
    check_impact(c, pid, {"id": control_material}, control)
    summary = program_record.handoff(c, pid)
    check(
        [claim["id"] for claim in summary["pending"]] == [a["claim_id"]],
        "The correction should flag only the original result for S-001",
    )
    check(
        not any(
            row["id"] in {control_material, control_run}
            for version in series["history"]
            for row in version["evidence"]
        ),
        "The independent control was used as evidence about the target sample",
    )
    bundle = await program_record.export(c, pid)
    with ZipFile(bundle) as archive:
        verify_archive(archive)
        check(
            json.loads(archive.read("handoff.json"))["hypotheses"] == [series],
            "Export differs from saved rankings",
        )
    report = {
        "case": "Synthetic LIMS correction",
        "ranking_author": "scripted researcher fixture",
        "live_model_calls": 0,
        "program_id": pid,
        "replayed_events": events,
        "measurements": [a, control, b],
        "independent_control": {
            "sample_id": control["sample_id"],
            "run_event_id": control_run,
            "material_version": control_material,
            "visible_at_initial_cutoff": True,
            "used_in_target_ranking": False,
            "pending_claims_after_correction": [p["id"] for p in summary["pending"]],
        },
        "series": series,
        "program_sha256": sha256_file(bundle),
    }
    shutil.copyfile(bundle, output / "program.zip")
    (output / "revisions.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run(args.project.resolve(), args.output.resolve()))
    print("Verified", len(result["series"]["history"]), "frozen rankings in", args.output)
