"""Recompute a registered report from an actual raw input, then propagate its correction."""

import pytest

from bioquorum.application import artifacts, candidates, materials, measured, programs, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.runtime.sandbox import bwrap_available, seatbelt_available
from bioquorum.storage.rebuild import rebuild
from bioquorum.tools import invoke
from bioquorum.tools.builtin.kernel import PYTHON_EXECUTE


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.skipif(not (bwrap_available() or seatbelt_available()), reason="needs isolation")
@pytest.mark.parametrize(
    "rows,mean,expected_grade",
    [(b"1.22\n1.26\n", 1.24, "recomputable"), (b"8\n9\n", 8.5, "sourced")],
)
async def test_registered_raw_recomputation_and_recall(tmp_path, rows, mean, expected_grade):
    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    ws.config["kernel"] = {"macos_sandbox": True, "network": False, "pixi": False}
    controls = ResearchControls(ws)
    pid = (await programs.create(controls, "Measured evidence trial"))["id"]
    sid = await programs.new_session(controls, pid, "Recompute concentration")
    ctx = workspace.tool_context(ws, controls.store, sid, PermissionPolicy.allow_all())

    async def register(name, content, kind="vendor_delivery"):
        async def chunks():
            yield content

        f = await artifacts.upload(controls, sid, name, Classification.PUBLIC, chunks())
        m = await materials.register(controls, pid, f["id"], kind, "Synthetic lab")
        return m["id"], f["path"]

    try:
        raw, path = await register("replicates.csv", b"concentration\n" + rows, "experimental_data")
        report, _ = await register("results.csv", b"Sample,Yield\nLot A,1.24\n")
        first = candidates.apply(
            controls,
            {
                "op": "register_candidate",
                "name": "Lot A",
                "source": "Fixture",
                "prior_revision": None,
            },
        )
        mapping = await measured.execute(
            controls,
            {
                "op": "confirm_mapping",
                "prior_revision": first["revision"],
                "template": "Yield report",
                "version": 1,
                "columns": {"candidate": "Sample", "value": "Yield"},
                "defaults": {
                    "property": "Concentration",
                    "unit": "mg/mL",
                    "method": "UV280",
                    "conditions": "PBS",
                },
            },
        )
        sourced = await measured.execute(
            controls,
            {
                "op": "import_table",
                "prior_revision": mapping["snapshot"]["revision"],
                "material_version_id": report,
                "mapping_version_id": mapping["result"]["mapping_id"],
            },
        )
        measurement = sourced["snapshot"]["measurements"][0]
        assert measurement["evidence_grade"] == "sourced"
        for snippet in (
            "bq.value('constant', 1.24, unit='mg/mL')",
            f"with open({path!r}) as source:\n    source.read()\nbq.value('constant', 1.24, unit='mg/mL')",
        ):
            execution = await invoke(PYTHON_EXECUTE, {"code": snippet, "input_files": [path]}, ctx)
            assert not execution.is_error, execution.text()
            rid = controls.store.read(sid, types=["run_finished"])[-1].payload["run_id"]
            sourced = await measured.execute(
                controls,
                {
                    "op": "link_recalculation",
                    "prior_revision": sourced["snapshot"]["revision"],
                    "measurement_id": measurement["id"],
                    "raw_material_version_id": raw,
                    "run_id": rid,
                    "value_name": "constant",
                    "tolerance": 0.01,
                    "tolerance_unit": "mg/mL",
                },
            )
            (evidence,) = sourced["snapshot"]["measurements"]
            assert evidence["evidence_grade"] == "sourced"
            assert evidence["recalculations"][-1]["matched"]
            assert not evidence["recalculations"][-1].get("reduction")
        code = (
            "import csv, statistics\n"
            f"with open({path!r}) as source:\n"
            "    result = statistics.mean(float(r['concentration']) for r in csv.DictReader(source))\n"
            "bq.value('mean_concentration', result, unit='mg/mL')"
        )
        execution = await invoke(PYTHON_EXECUTE, {"code": code, "input_files": [path]}, ctx)
        assert not execution.is_error, execution.text()
        rid = controls.store.read(sid, types=["run_finished"])[-1].payload["run_id"]
        run = next(r for r in candidates.snapshot(controls)["sources"]["runs"] if r["id"] == rid)
        checked = await measured.execute(
            controls,
            {
                "op": "link_recalculation",
                "prior_revision": sourced["snapshot"]["revision"],
                "measurement_id": measurement["id"],
                "raw_material_version_id": raw,
                "run_id": run["id"],
                "value_name": "mean_concentration",
                "tolerance": 0.01,
                "tolerance_unit": "mg/mL",
            },
        )
        (result,) = checked["snapshot"]["measurements"]
        assert result["evidence_grade"] == expected_grade
        reduction = result["recalculations"][-1]["reduction"]
        assert reduction["operation"] == "mean" and reduction["output"]["value"] == mean

        rebuild(controls.store.db)
        assert candidates.snapshot(controls)["measurements"] == [result]
        assert (
            raw in result["dependency_material_ids"] and run["id"] in result["dependency_run_ids"]
        )
        assert candidates.inspect_run(controls, run["id"])["values"]
        details = candidates.detail(controls, result["candidate_id"])
        assert raw in {material["id"] for material in details["sources"]["materials"]}
        assert run["id"] in {item["id"] for item in details["sources"]["runs"]}
        await materials.withdraw(controls, pid, raw, "Source data recalled")
        (result,) = candidates.snapshot(controls)["measurements"]
        assert result["needs_review"]
    finally:
        await ctx.require_kernels().shutdown_all()
        controls.store.db.engine.dispose()
