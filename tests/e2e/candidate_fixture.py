"""Open an old research project and leave a real tool proposal for the browser to review."""

from pathlib import Path
from zipfile import ZipFile

from bioquorum.application import candidates, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import invoke
from bioquorum.tools.candidate_proposals import PROPOSE


async def candidate_controls(root: Path) -> ResearchControls:
    fixture = Path(__file__).resolve().parents[2] / "examples/v1/projects/correction.zip"
    with ZipFile(fixture) as archive:
        archive.extractall(root)

    def no_model(*args):
        raise AssertionError("Candidate ledger browser controls must work offline")

    ws = workspace.load(root)
    controls = ResearchControls(ws, make_client=no_model)
    view = candidates.apply(
        controls,
        dict(op="register_candidate", prior_revision=None, name="Archive sample", source="Intake"),
    )
    run = view["sources"]["runs"][0]
    result = run["values"][0]
    proposed = await invoke(
        PROPOSE,
        dict(
            candidate_id=view["candidates"][0]["id"],
            property_name="Archived calculation",
            kind="computed",
            method="Recorded calculation",
            run_id=run["id"],
            locator=result["name"],
            value=result["value"],
            unit=result.get("unit") or "unknown",
        ),
        workspace.tool_context(ws, controls.store, run["session_id"], PermissionPolicy.allow_all()),
    )
    assert not proposed.is_error, proposed.text()
    return controls
