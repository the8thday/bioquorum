"""Only caller-supplied sequences are visible from the dedicated MCP exit."""

import json

import mcp_types
from mcp import Client
from typer.testing import CliRunner

from bioquorum.application import candidates, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.cli import main
from bioquorum.core.messages import UNTRUSTED_OPEN
from bioquorum.storage.events import EventStore


def test_standalone_mcp_exit_exposes_only_local_checks_and_records_a_fenced_result(
    tmp_path, monkeypatch
):
    ws = workspace.init_project(tmp_path)

    async def exercise(server):
        async with Client(server) as client:
            assert [t.name for t in (await client.list_tools()).tools] == [
                "check_antibody_sequences"
            ]
            data = {"chains": {"chain": "NGSAM"}, "scheme": "IMGT"}
            for change in (
                {"scheme": "EU"},
                {"construct_id": "unrelated"},
                {"chains": {"X": "N-G"}},
            ):
                assert (await client.call_tool("check_antibody_sequences", data | change)).is_error
            result = await client.call_tool("check_antibody_sequences", data)
            assert not result.is_error
            item = result.content[0]
            assert isinstance(item, mcp_types.TextContent)
            body = item.text
            assert body.startswith(UNTRUSTED_OPEN)
            assert "n_glycosylation" in body and "deamidation" in body

    monkeypatch.setattr(main, "serve_stdio", exercise)
    result = CliRunner().invoke(main.app, ["mcp", "antibody", "-C", str(tmp_path)])
    assert result.exit_code == 0, (result.output, result.exception)
    events = list(EventStore(ws.database()).iter_all())
    assert events[-1].type == "tool_call_finished"
    assert events[-1].payload["result"]["trust"] == "untrusted"
    assert events[-1].causation_id == events[-2].id
    assert all("measurement" not in event.type for event in events)


def test_candidate_check_command_uses_registered_construct_without_mutating_it(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    ledger = candidates.apply(
        controls, dict(op="register_candidate", name="Ab", source="fixture", prior_revision=None)
    )
    ledger = candidates.apply(
        controls,
        dict(
            op="register_construct",
            candidate_id=ledger["candidates"][0]["id"],
            format="Fab",
            chains={"H": "MWNS"},
            prior_revision=ledger["revision"],
        ),
    )
    cid = ledger["constructs"][0]["id"]
    runner = CliRunner()
    args = ["candidate", "check", cid, "-C", str(tmp_path), "--scheme"]
    result = runner.invoke(main.app, [*args, "Chothia"])
    assert result.exit_code == 0, (result.output, result.exception)
    report = json.loads(result.output)
    assert report["scheme"] == "Chothia" and report["construct_id"] == cid
    assert report["checks"]["cdr"]["status"] == "not_checked"
    assert report["checks"]["sites"]["status"] == "partial"
    assert runner.invoke(main.app, [*args, "EU"]).exit_code != 0
    assert candidates.snapshot(controls) == ledger
