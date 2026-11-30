"""Verify the delivered example's same-name control directly from its archived evidence."""

import csv
import json
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import ZipFile

from bioquorum.core.hashing import sha256_bytes, sha256_file


def test_three_runs_keep_control_separate_from_revised_sample():
    example = Path(__file__).resolve().parents[2] / "examples/v1.3"
    report = json.loads((example / "revisions.json").read_text())
    bundle = example / "program.zip"
    assert sha256_file(bundle) == report["program_sha256"]
    measurements = report["measurements"]
    assert len({m["run_id"] for m in measurements}) == 3
    with ZipFile(bundle) as archive:
        handoff = json.loads(archive.read("handoff.json"))
        materials = {m["id"]: m for m in handoff["materials"]}
        actual = {}
        for measure in measurements:
            material = materials[measure["material_version"]]
            source = material["institution"]
            key = (source["sample_id"], source["record_id"], source["revision"])
            assert source["sample_name"] == "Tube A"
            raw = archive.read("objects/" + material["hash"])
            assert sha256_bytes(raw) == measure["input_sha256"]
            (csv_row,) = csv.DictReader(StringIO(raw.decode()))
            assert csv_row["sample_id"] == source["sample_id"]
            actual[key] = float(csv_row["concentration"])
            assert actual[key] == measure["value"] and measure["unit"] == "ng/mL"
            with ZipFile(
                BytesIO(archive.read("sessions/" + measure["session_id"] + ".zip"))
            ) as session:
                (run,) = json.loads(session.read("manifest.json"))["run_records"]
                assert run["run_id"] == measure["run_id"] and not run["synthetic"]
            assert measure["sample_id"] == key[0] and measure["record_id"] == key[1]
        assert actual == {
            ("S-001", "M-001", "r1"): 8,
            ("S-001", "M-001", "r2"): 12,
            ("S-002", "M-002", "r1"): 5,
        }
        control = next(m for m in measurements if m["sample_id"] == "S-002")
        initial = next(
            m for m in measurements if m["sample_id"] == "S-001" and m["revision"] == "r1"
        )
        assert [p["id"] for p in handoff["pending"]] == [initial["claim_id"]]
        assert all(
            not any(
                s["id"] in {control["material_version"], control["run_event_id"]}
                for s in revision["evidence"]
            )
            for revision in handoff["hypotheses"][0]["history"]
        )
