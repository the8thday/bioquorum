import json

import pytest
from tests.unit.application.test_materials import upload
from typer.testing import CliRunner

from bioquorum.application import (
    candidates,
    materials,
    measured,
    program_lineage,
    programs,
    workspace,
)
from bioquorum.application.controls import ConflictError, ResearchControls
from bioquorum.cli.main import app
from bioquorum.sdk import open_project

MAPPING = {
    "op": "confirm_mapping",
    "template": "Release report",
    "version": 1,
    "sheet": "",
    "columns": {"candidate": "Sample", "value": "Result"},
    "defaults": {"property": "KD", "method": "SPR", "unit": "nM"},
}


@pytest.mark.anyio
async def test_measured_commands_import_and_trace_a_corrected_table(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    program_id = (await programs.create(controls, "Batch release"))["id"]
    sid = await programs.new_session(controls, program_id, "Initial report")
    file_id = await upload(controls, sid, b"Sample,Result\nHit 9,16\n")
    source = await materials.register(controls, program_id, file_id, "vendor_delivery", "Report 1")
    view = candidates.apply(
        controls,
        {"op": "register_candidate", "name": "Hit 9", "source": "Screen", "prior_revision": None},
    )
    with pytest.raises(ConflictError):
        await measured.execute(controls, {**MAPPING, "prior_revision": None})
    saved = await measured.execute(controls, {**MAPPING, "prior_revision": view["revision"]})
    version = saved["result"]["mapping_id"]
    imported = await measured.execute(
        controls,
        {
            "op": "import_table",
            "material_version_id": source["id"],
            "mapping_version_id": version,
            "prior_revision": saved["snapshot"]["revision"],
        },
    )
    (row,) = imported["snapshot"]["measurements"]
    assert row["value"] == 16 and row["evidence_grade"] == "sourced"
    assert row["attribution_status"] == "confirmed" and not row["needs_review"]
    assert candidates.detail(controls, row["candidate_id"])["imports"][0]["id"] == row["import_id"]
    with pytest.raises(ValueError):
        await measured.execute(
            controls,
            {
                **MAPPING,
                "version": 2,
                "project_id": "foreign",
                "prior_revision": imported["snapshot"]["revision"],
            },
        )
    revised = await upload(controls, sid, b"Sample,Result\nHit 9,12\n")
    await materials.supersede(controls, program_id, source["id"], revised, "Report 2", "Correction")
    (impact,) = program_lineage.downstream(controls, program_id, source["id"])["measurements"]
    assert impact["id"] == row["id"] and impact["needs_review"]
    async with open_project(tmp_path) as project:
        ledger = project.candidate_ledger()
        assert ledger.measurements[0]["needs_review"] and ledger.mappings[0]["id"] == version
        assert ledger.imports[0]["material_version_id"] == source["id"]


def test_cli_accepts_revisioned_mapping_and_lists_measurement_command_schema(tmp_path):
    wk = tmp_path / "project"
    workspace.init_project(wk)
    command = tmp_path / "mapping.json"
    command.write_text(json.dumps({**MAPPING, "prior_revision": None}))
    runner = CliRunner()
    result = runner.invoke(app, ["candidate", "measured", str(command), "-C", str(wk)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["result"]["mapping_id"]
    schema = runner.invoke(app, ["candidate", "measured-schema"])
    assert schema.exit_code == 0 and "import_table" in json.loads(schema.output)
