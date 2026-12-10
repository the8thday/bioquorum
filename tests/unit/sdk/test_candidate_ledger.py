import json
from pathlib import Path
from typing import Any, cast
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from bioquorum.cli.main import app
from bioquorum.sdk import SDKError, open_project


@pytest.mark.anyio
async def test_sdk_reads_a_frozen_candidate_ledger_alongside_older_records(tmp_path):
    fixture = Path(__file__).resolve().parents[3] / "examples/v1/projects/correction.zip"
    with ZipFile(fixture) as archive:
        archive.extractall(tmp_path)
    async with open_project(tmp_path) as old:
        assert old.candidate_ledger().candidates == ()
        programs = old.programs()
        sessions = old.sessions()
        materials = old.materials(programs[0].id)
    result = CliRunner().invoke(
        app, ["candidate", "create", "Clone 7", "--source", "Bench log", "-C", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    saved = json.loads(result.output)
    async with open_project(tmp_path) as current:
        ledger = current.candidate_ledger()
        (row,) = ledger.candidates
        assert ledger.revision == saved["revision"] and row["id"] == saved["candidates"][0]["id"]
        assert row["name"] == "Clone 7" and row["parent_ids"] == ()
        assert ledger.measurements == ()
        with pytest.raises(TypeError):
            cast(Any, row)["name"] = "Changed"
        detail = current.candidate(str(row["id"]))
        assert detail["candidate"] == row
        aliases = cast(Any, detail["aliases"])
        assert aliases[0]["source"] == "Bench log"
        with pytest.raises(TypeError):
            aliases[0]["source"] = "Changed"
        with pytest.raises(SDKError) as missing:
            current.candidate("absent")
        assert missing.value.code == "not_found"
        assert current.programs() == programs and current.sessions() == sessions
        assert current.materials(programs[0].id) == materials
    with pytest.raises(SDKError) as closed:
        current.candidate_ledger()
    assert closed.value.code == "closed"
