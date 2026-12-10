import json
from pathlib import Path
from zipfile import ZipFile

from typer.testing import CliRunner

from bioquorum.application import workspace
from bioquorum.cli.main import app
from bioquorum.storage.events import EventStore


def test_candidate_commands_open_an_old_project_record_status_and_reject_stale_edits(tmp_path):
    fixture = Path(__file__).resolve().parents[2] / "examples/v1/projects/correction.zip"
    with ZipFile(fixture) as archive:
        archive.extractall(tmp_path)
    runner = CliRunner()

    def invoke(*args):
        return runner.invoke(app, ["candidate", *args, "-C", str(tmp_path)])

    empty = invoke("list")
    assert empty.exit_code == 0, empty.output
    assert json.loads(empty.output) == {"revision": None, "candidates": []}
    created = invoke("create", "Clone 7", "--source", "First screening log")
    assert created.exit_code == 0, created.output
    state = json.loads(created.output)
    candidate_id = state["candidates"][0]["id"]
    assert state["candidates"][0]["sequence_status"] == "unsequenced"
    command = tmp_path / "pause.json"
    command.write_text(
        json.dumps(
            {
                "op": "change_status",
                "prior_revision": state["revision"],
                "candidate_id": candidate_id,
                "status": "paused",
                "reason": "Awaiting batch records",
            }
        )
    )
    saved = invoke("apply", str(command))
    assert saved.exit_code == 0, saved.output
    assert json.loads(saved.output)["candidates"][0]["status"] == "paused"
    stale = invoke("apply", str(command))
    assert stale.exit_code != 0
    shown = invoke("show", candidate_id)
    assert shown.exit_code == 0 and "Awaiting batch records" in shown.output
    assert json.loads(invoke("list").output)["revision"] == json.loads(saved.output)["revision"]
    assert invoke("show", "missing").exit_code != 0
    assert "register_construct" in runner.invoke(app, ["candidate", "schema"]).output


def test_candidate_command_respects_the_project_writer_lock(tmp_path):
    ws = workspace.init_project(tmp_path)
    store = EventStore(ws.database())
    before = store.count()
    with workspace.project_lock(tmp_path):
        result = CliRunner().invoke(
            app, ["candidate", "create", "Clone 8", "--source", "Log", "-C", str(tmp_path)]
        )
        assert result.exit_code != 0 and "owns this project" in result.output
    assert store.count() == before
