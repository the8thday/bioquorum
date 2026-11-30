"""Exercise the installed SDK, CLI and HTTP service on disposable offline projects."""

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from zipfile import ZipFile

from smoke_workbench import running_workbench

from bioquorum import sdk
from bioquorum.sdk import SDKError, open_project

REPO = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-I"]
CLI = [*PYTHON, "-m", "bioquorum.cli.main"]


def run(args: list[str], root: Path) -> str:
    return subprocess.check_output(args, cwd=root, text=True, timeout=45).strip()


def extract(archive: Path, project: Path):
    with ZipFile(archive) as data:
        data.extractall(project)


def contents(url: str, *, post=False) -> bytes:
    request = Request(url)
    if post:
        request = Request(
            url,
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": url.split("/api/")[0]},
        )
    with urlopen(request, timeout=15) as response:
        return response.read()


def installed_contract(tmp: Path):
    root = tmp / "correction"
    extract(REPO / "examples/v1/projects/correction.zip", root)
    script = tmp / "read_correction.py"
    shutil.copyfile(REPO / "examples/v1.5/read_correction.py", script)
    rows = json.loads(run([*PYTHON, str(script), str(root)], root))
    assert [(r["version"], r["value"], r["unit"]) for r in rows] == [(1, 3.0, "AU"), (2, 8.0, "AU")]
    assert rows[0]["input_sha256"] != rows[1]["input_sha256"]
    sessions = run([*CLI, "sessions"], root)
    assert all(r["session_id"] in sessions for r in rows)

    # Terminate at the boundary after recording the request, before the async worker can run.
    code = """
import asyncio, json, os
from bioquorum.sdk import open_project, new_request_id
async def start():
    async with open_project('.') as p:
        sid = p.new_session("Interrupted notebook")
        rid = new_request_id()
        turn = p.submit(sid, "Offline interruption check", request_id=rid)
        print(json.dumps([sid, rid, turn.id]), flush=True)
        os._exit(0)
asyncio.run(start())
"""
    sid, rid, tid = json.loads(run([*PYTHON, "-c", code], root))
    assert tid in run([*CLI, "db", "events", sid], root)

    with running_workbench([*CLI, "workbench"], root) as base:
        turns = json.loads(contents(f"{base}api/sessions/{sid}"))["turns"]
        assert [(r["id"], r["status"]) for r in turns] == [(tid, "interrupted")]
        for row in rows:
            url = f"{base}api/sessions/{row['session_id']}"
            detail = json.loads(contents(f"{url}/answers/{row['answer_id']}/value/{row['run_id']}"))
            assert any(
                v["value"] == row["value"] and v["unit"] == row["unit"] for v in detail["values"]
            )
            original = contents(f"{url}/bundles/{row['bundle_id']}")
            assert original == Path(row["bundle_path"]).read_bytes()
            new = json.loads(contents(f"{url}/bundles", post=True))
            exported = contents(f"{url}/bundles/{new['id']}")
            with ZipFile(io.BytesIO(original)) as a, ZipFile(io.BytesIO(exported)) as b:
                first, second = (json.loads(z.read("manifest.json")) for z in (a, b))
                assert (
                    first["runs"] == second["runs"]
                    and first["run_records"] == second["run_records"]
                )

    async def reuse_receipt():
        async with open_project(root) as project:
            turn = project.submit(sid, "Offline interruption check", request_id=rid)
            assert turn.id == tid and turn.status == "interrupted"

    asyncio.run(reuse_receipt())
    print(
        "Verified both material versions, bound values, bundles and interrupted turn across entries."
    )


async def denied_contract(tmp: Path):
    root = tmp / "restricted"
    root.mkdir()
    run([*CLI, "project", "init", "--classification", "confidential"], root)
    (root / "bioquorum.toml").write_text(
        '[providers.openai]\nallowed_classifications = ["public"]\n'
        'base_url = "http://127.0.0.1:1/v1"\n'
        '[roles]\nworker = "openai:offline"\nreviewer = "openai:offline"\n'
    )
    async with open_project(root) as project:
        sid = project.new_session("Check clearance")
        turn = project.submit(sid, "Check this offline record")
        result = await project.wait(sid, turn.id, timeout=10)
        assert result.status == "failed" and result.error == "policy_denied"
        assert project.usage(sid).calls == 0
        marker = "private-fixture-marker"
        try:
            project.turn(sid, marker)
        except SDKError as exc:
            assert exc.code == "not_found" and marker not in str(exc)
        else:
            raise AssertionError("Missing turn was accepted")
    assert json.loads(run([*CLI, "usage", sid], root))["session"]["total"]["calls"] == 0
    with running_workbench([*CLI, "workbench"], root) as base:
        (row,) = json.loads(contents(f"{base}api/sessions/{sid}"))["turns"]
        assert row["id"] == turn.id and row["error_code"] == "policy_denied"
    print("Verified the classification refusal and zero completed model calls.")


async def historical_contract(tmp: Path):
    for minor in range(6, 13):
        project = tmp / f"v0.{minor}"
        extract(REPO / f"tests/fixtures/compat/v0.{minor}.zip", project)
        async with open_project(project) as sdk:
            original = {s.id for s in sdk.sessions(include_archived=True)}
            assert original
        run([*CLI, "db", "rebuild"], project)
        async with open_project(project) as sdk:
            assert {s.id for s in sdk.sessions(include_archived=True)} == original
            added = sdk.new_session("Follow-up from the installed SDK")
        async with open_project(project) as sdk:
            assert {s.id for s in sdk.sessions(include_archived=True)} == {*original, added}
    print("Verified SDK reopen, CLI rebuild and follow-up for v0.6 through v0.12.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bq-sdk-wheel-") as directory:
        tmp = Path(directory)
        origin = Path(run([*PYTHON, "-c", "import bioquorum.sdk as s; print(s.__file__)"], tmp))
        if (
            not origin.samefile(sdk.__file__)
            or origin.resolve().is_relative_to(REPO / "src")
            or not origin.with_name("py.typed").is_file()
        ):
            raise SystemExit(
                "Run this check with the installed wheel and clear any source PYTHONPATH."
            )
        os.environ["BQ_CONFIG"] = str(tmp / "unused.toml")
        os.environ["COLUMNS"] = "180"
        installed_contract(tmp)
        asyncio.run(denied_contract(tmp))
        asyncio.run(historical_contract(tmp))
