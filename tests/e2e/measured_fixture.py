"""Prepare registered reports for the measured evidence workbench contract."""

from pathlib import Path

from bioquorum.application import artifacts, candidates, materials, programs, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification


async def measured_controls(root: Path) -> ResearchControls:
    ws = workspace.init_project(root, name="CRO intake", classification=Classification.PUBLIC)

    def no_model(*args):
        raise AssertionError("Measured evidence workbench smoke tests run offline")

    controls = ResearchControls(ws, make_client=no_model)
    program = (await programs.create(controls, "Partner deliveries"))["id"]
    session = await programs.new_session(controls, program, "Report intake")
    view = candidates.snapshot(controls)
    for name in ("Clone A7", "Clone B2"):
        view = candidates.apply(
            controls,
            dict(
                op="register_candidate", prior_revision=view["revision"], name=name, source="Intake"
            ),
        )
    assets = Path(__file__).resolve().parents[2] / "evals" / "assets" / "v1.6-measured"
    content = {
        "cro-table.csv": b"Clone,Result\nClone A7,2.9\nClone B2,4.0\n",
        "dev-binding.pdf": (assets / "dev-binding.pdf").read_bytes(),
        "measured-scan.pdf": (Path(__file__).parent / "fixtures/measured-scan.pdf").read_bytes(),
    }

    async def chunks(raw: bytes):
        yield raw

    for filename, raw in content.items():
        row = await artifacts.upload(
            controls, session, filename, Classification.PUBLIC, chunks(raw)
        )
        await materials.register(controls, program, row["id"], "vendor_delivery", "CRO fixture")
    return controls
