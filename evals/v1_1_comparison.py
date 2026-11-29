"""Exercise the frozen v1.1 protocol on staged GEO material and an independent fixture."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import math
import shutil
import sys
import time
from pathlib import Path

import v05_geo_analysis as geo
from v02_demo import DemoClient

from bioquorum.application import research, verify, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core import events as ev
from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_file

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "questions/v1_1"
PROTOCOL = FIXTURES / "protocol.json"
MANIFEST = HERE.parent / "examples/v09/data/geo-inputs.json"

# These cells execute in an independent Jupyter kernel for the source and each arm.
HELDOUT_CELL = """import csv
from statistics import mean

quality_floor = 20
with open("data/donors.csv", newline="") as stream:
    pairs = [float(r["delta"]) for r in csv.DictReader(stream) if int(r["quality"]) >= quality_floor]
if not pairs:
    raise ValueError("No paired donors meet the quality floor")
bq.value("mean_delta", mean(pairs), unit="a.u.")
bq.value("retained_pairs", len(pairs), unit="donors")
"""
GEO_QC = """
minimum_genes = 200
mt_ceiling = 10
genes = pd.read_csv("data/GSE96583_batch2.genes.tsv.gz", sep="\\t", header=None)
mt = genes[1].str.startswith("MT-", na=False).to_numpy()
metadata = pd.read_csv("data/GSE96583_batch2.total.tsne.df.tsv.gz", sep="\\t", index_col=0)
retained = 0
retained_umi = 0
seen = set()
with tarfile.open("data/GSE96583_RAW.tar") as archive:
    for acc, matrix_id, condition in SAMPLES:
        raw, gene, cell, counts, n_genes = read_sample(archive, acc, matrix_id)
        if n_genes != len(mt):
            raise ValueError("Feature list and matrix differ")
        keys = author_barcodes(metadata, raw, condition)
        seen.update(keys)
        info = align_metadata(metadata, keys, condition)
        totals = np.bincount(cell, weights=counts, minlength=len(keys))
        detected = np.bincount(cell, minlength=len(keys))
        mt_counts = np.bincount(cell[mt[gene]], weights=counts[mt[gene]], minlength=len(keys))
        eligible = (detected >= minimum_genes) & info["multiplets"].eq("singlet").to_numpy()
        passed, _, report = mitochondrial_qc(mt_counts, totals, eligible, mt_ceiling)
        retained += int(np.count_nonzero(eligible & passed))
        retained_umi += int(totals[eligible & passed].sum())
        bq.value("mt_umi_" + condition, report["umi"], unit="UMI")
if seen != set(metadata.index):
    raise ValueError("Incomplete coverage of the annotated libraries")
bq.value("cells_after", retained, unit="barcodes")
bq.value("retained_umi", retained_umi, unit="UMI")
"""


def geo_cell() -> str:
    helpers = (geo.read_sample, geo.author_barcodes, geo.align_metadata, geo.mitochondrial_qc)
    return (
        "import gzip, tarfile\nfrom tarfile import TarFile\nimport numpy as np\nimport pandas as pd\n"
        + f"SAMPLES = {geo.SAMPLES!r}\n"
        + "\n".join(inspect.getsource(func) for func in helpers)
        + GEO_QC
    )


async def seed(root: Path, case: str, data: Path, definition: dict) -> None:
    ws = workspace.init_project(root, name=f"v1.1 {case}", classification=Classification.PUBLIC)
    config = "[connectors]\npublic_sources = false\n"
    if sys.platform == "darwin":
        config += "[kernel]\nmacos_sandbox = true\n"
    (root / "bioquorum.toml").write_text(config)
    ws = workspace.load(root, global_config=root / "absent-global.toml")
    (root / "data").mkdir()
    if case == "public":
        inputs = []
        for item in json.loads(MANIFEST.read_text()):
            name = item["filename"]
            path = data / name
            if sha256_file(path) != item["sha256"]:
                raise ValueError(f"GEO input mismatch: {name}")
            inputs.append("data/" + name)
            shutil.copyfile(path, root / inputs[-1])
        cell = geo_cell()
        answer = "The QC selection retains {{cells_after}} author singlet barcodes."
    else:
        inputs = ["data/donors.csv"]
        shutil.copyfile(FIXTURES / "donors.csv", root / inputs[0])
        cell = HELDOUT_CELL
        answer = "The donor mean paired difference is {{mean_delta}}."
    controls = ResearchControls(ws)
    sid = controls.new_session(definition["decision"])
    client = DemoClient(
        controls.store,
        [("python_execute", {"code": cell, "input_files": inputs})],
        answer,
        [{"text": answer, "kind": "numeric"}],
    )
    turn = await research.execute(
        ws,
        controls.store,
        sid,
        definition["decision"],
        client=client,
        permissions=lambda servers: workspace.default_permissions(ws, allow=[], servers=servers),
        max_steps=4,
    )
    await research.audit(ws, controls.store, sid, client, answer_event_id=turn.answer_event_id)
    events = [e.parsed() for e in controls.store.read(sid)]
    failures = [p.error for p in events if isinstance(p, ev.RunFailed)]
    if failures:
        raise RuntimeError(f"Source kernel failed: {failures}")
    (run,) = [p for p in events if isinstance(p, ev.RunStarted)]
    (claim,) = [p for p in events if isinstance(p, ev.ClaimExtracted)]
    if not claim.refs:
        raise RuntimeError("Source claim has no evidence")
    bundle = await verify.export_bundle(controls, sid)
    source = dict(
        session_id=sid,
        claim_id=claim.claim_id,
        run_id=run.run_id,
        bundle=bundle["id"],
        protocol_sha256=sha256_file(PROTOCOL),
    )
    (root / "source.json").write_text(json.dumps(source, indent=2) + "\n")
    print(f"{case}: bound source and standalone bundle ready", flush=True)


async def compare(root: Path, case: str, definition: dict) -> None:
    from bioquorum.application import comparison_commands, comparison_execution, comparisons
    from bioquorum.application.comparison_export import offline_html
    from bioquorum.core.comparison import ComparisonSpec

    source = json.loads((root / "source.json").read_text())
    if source["protocol_sha256"] != sha256_file(PROTOCOL):
        raise ValueError("The fixture protocol changed after source preparation")
    ws = workspace.load(root, global_config=root / "absent-global.toml")
    controls = ResearchControls(ws)
    sid = source["session_id"]
    spec = ComparisonSpec.model_validate(
        {
            **{
                k: definition[k]
                for k in (
                    "metric",
                    "unit",
                    "analysis_unit",
                    "baseline_method",
                    "direction",
                    "threshold",
                    "variants",
                    "untested",
                )
            },
            "claim_id": source["claim_id"],
            "run_id": source["run_id"],
            "author": "BioQuorum v1.1 evaluation",
            "origin": "backfilled" if case == "public" else "prospective",
        }
    )
    prior_status = controls.store.read(sid, types=["claim_status_changed"])
    # Preserve the originally exported ZIP and also exercise an independent export after comparison.
    source_bundle = verify.bundle_file(controls, sid, source["bundle"])
    source_digest = sha256_file(source_bundle)
    if comparisons.comparison_records(controls.store, sid):
        raise ValueError("Use a new evaluation project to measure fresh execution time")
    frozen = await comparison_commands.plan(controls, sid, spec)
    if frozen["spec"] != spec.model_dump(mode="json"):
        raise ValueError("Existing plan differs from the evaluation protocol")
    cid = frozen["comparison_id"]
    began = time.monotonic()
    result = await comparison_execution.execute(controls, sid, cid)
    seconds = time.monotonic() - began
    rows = result["rows"]
    statuses = [r["status"] for r in rows]
    expected = definition["expected"]
    observed_values = [r["value"] for r in rows]
    value_matches = [
        (value is None and wanted is None)
        or (isinstance(value, (float, int)) and wanted is not None and math.isclose(value, wanted))
        for value, wanted in zip(observed_values, definition["expected_values"], strict=True)
    ]
    actual_runs = [
        ev
        for row in rows
        if row["session_id"]
        for ev in controls.store.read(row["session_id"], types=["run_started"])
    ]
    path = root / "comparison.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    (root / "comparison.html").write_text(offline_html(result), encoding="utf-8")
    # No kernel or original working directory is required to serialize the offline view again.
    reopened = ResearchControls(workspace.load(root, global_config=root / "absent-global.toml"))
    same_record = comparisons.comparison_record(reopened.store, sid, cid) == json.loads(
        path.read_text()
    )
    same_status = prior_status == reopened.store.read(sid, types=["claim_status_changed"])
    new_bundle = await verify.export_bundle(reopened, sid)
    from zipfile import ZipFile

    with ZipFile(verify.bundle_file(reopened, sid, new_bundle["id"])) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    score = {
        "case": case,
        "comparison_id": cid,
        "source_run_id": source["run_id"],
        "protocol_sha256": source["protocol_sha256"],
        "expected": expected,
        "observed": statuses,
        "expected_values": definition["expected_values"],
        "observed_values": observed_values,
        "missed_sensitive": sum(
            s == "changed" and t != s for s, t in zip(expected, statuses, strict=True)
        ),
        "spurious_sensitive": sum(
            t == "changed" and t != s for s, t in zip(expected, statuses, strict=True)
        ),
        "planned_variants": result["summary"]["planned_variants"],
        "source_runs": 1,
        "additional_kernel_runs": len(actual_runs),
        "arm_seconds": [r["elapsed_s"] for r in rows],
        "command_seconds": seconds,
        "reopened_record_matches": same_record,
        "trust_events_unchanged": same_status,
        "original_bundle_sha256": source_digest,
        "original_bundle_intact": source_digest == sha256_file(source_bundle),
        "new_source_bundle_runs": [r["run_id"] for r in manifest["runs"]],
    }
    (root / "score.json").write_text(json.dumps(score, indent=2) + "\n")
    if (
        statuses != expected
        or not all(value_matches)
        or not same_record
        or not same_status
        or not score["original_bundle_intact"]
        or len(actual_runs) != len(expected)
        or score["new_source_bundle_runs"] != [source["run_id"]]
    ):
        raise RuntimeError(f"{case}: evaluation mismatch; inspect {path.name} and score.json")
    print(json.dumps(score), flush=True)


async def main(args: argparse.Namespace) -> None:
    definitions = json.loads(PROTOCOL.read_text())
    for case in args.cases:
        root = args.output.resolve() / case
        definition = definitions[case]
        if args.phase != "compare":
            await seed(root, case, args.data, definition)
        if args.phase != "seed":
            await compare(root, case, definition)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New evaluation directory")
    parser.add_argument("--data", type=Path, default=MANIFEST.parent)
    parser.add_argument(
        "--cases", nargs="+", choices=("public", "heldout"), default=["public", "heldout"]
    )
    parser.add_argument("--phase", choices=("all", "seed", "compare"), default="all")
    asyncio.run(main(parser.parse_args()))
