"""Follow one deposited Fab record from the public research line into its ledger."""

import runpy
from pathlib import Path

import pytest

from bioquorum.runtime.sandbox import bwrap_available, seatbelt_available
from bioquorum.sdk import open_project


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.skipif(not (bwrap_available() or seatbelt_available()), reason="needs isolation")
async def test_her2_ledger_links_the_deposited_chains_and_actual_calculation(tmp_path):
    seed = runpy.run_path(str(Path(__file__).resolve().parents[2] / "examples/v11/prepare.py"))[
        "seed"
    ]
    result = await seed(tmp_path, include_candidate=True)
    async with open_project(tmp_path) as project:
        ledger = project.candidate_ledger()
        (candidate,) = ledger.candidates
        (construct,) = ledger.constructs
        (measurement,) = ledger.measurements
        (fasta,) = (m for m in project.materials(result["program"]) if m.name == "1N8Z.fasta")
        (count,) = (v for v in project.values(result["session"]) if v.name == "fab_sites")
        assert (
            candidate["id"] == result["candidate"] and candidate["sequence_status"] == "sequenced"
        )
        assert construct["material_version_id"] == fasta.id and construct["format"] == "Fab"
        assert measurement["candidate_id"] == candidate["id"]
        assert measurement["construct_id"] == construct["id"] and measurement["batch_id"] is None
        assert measurement["value"] == count.value == 14
        assert measurement["unit"] == count.unit == "1"
        assert measurement["kind"] == "computed" and measurement["run_id"] == count.run_id
        assert ledger.batches == ()
