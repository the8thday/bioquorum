"""Project-scoped on-demand checks use the ledger's immutable inputs and tool audit."""

import json
from pathlib import Path

import httpx2
import pytest

from bioquorum.application import (
    artifacts,
    candidates,
    construct_checks,
    materials,
    programs,
    workspace,
)
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Actor, Classification
from bioquorum.core.ids import new_id
from bioquorum.server.app import create_app

pytestmark = pytest.mark.anyio
HOST = "127.0.0.1:8181"
ORIGIN = "http://" + HOST
ROUTE = "/api/candidates/checks"


def _construct(controls, chains, material_version_id=None):
    ledger = candidates.apply(
        controls,
        dict(op="register_candidate", prior_revision=None, name="Clone 1", source="Screen"),
    )
    ledger = candidates.apply(
        controls,
        dict(
            op="register_construct",
            candidate_id=ledger["candidates"][0]["id"],
            prior_revision=ledger["revision"],
            format="Fab",
            chains=chains,
            material_version_id=material_version_id,
        ),
    )
    return dict(
        construct_id=ledger["constructs"][0]["id"], prior_revision=ledger["revision"], scheme="IMGT"
    )


async def _register(controls, content):
    pid = (await programs.create(controls, "Sequence review"))["id"]
    sid = await programs.new_session(controls, pid, "Check deposit")

    async def stream():
        yield content

    uploaded = await artifacts.upload(
        controls, sid, "chains.fasta", Classification.PUBLIC, stream()
    )
    return await materials.register(controls, pid, uploaded["id"], "vendor_delivery", "Deposit")


async def test_owner_checks_are_audited_but_never_grade_or_change_the_ledger(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    request = _construct(controls, {"H": "QVNSTGW"})
    before = candidates.snapshot(controls)
    app = create_app(controls, HOST)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as http:
        assert (await http.post(ROUTE, json=request)).status_code == 403
        http.headers["Origin"] = ORIGIN
        for forged in (
            {"chains": {"H": "ACDE"}},
            {"project_id": "other"},
            {"scheme": "EU"},
            {"material_version_id": "another"},
            {"trust": "trusted"},
        ):
            assert (await http.post(ROUTE, json=request | forged)).status_code == 400
        stale = await http.post(ROUTE, json=request | {"prior_revision": None})
        assert stale.status_code == 409
        missing = await http.post(ROUTE, json=request | {"construct_id": new_id()})
        assert missing.status_code == 400
        result = await http.post(ROUTE, json=request)
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        report = result.json()
    assert report["construct_id"] == request["construct_id"]
    assert report["sequence_hash"] == before["constructs"][0]["sequence_hash"]
    assert report["revision"] == before["revision"]
    assert report["checks"]["consistency"]["status"] == "not_checked"
    assert report["material_version_id"] is None
    assert candidates.snapshot(controls) == before
    start, end = list(controls.store.iter_all())[-2:]
    assert start.type == "tool_call_requested" and start.actor == Actor.USER
    assert start.session_id is None and start.payload["permission"] == "read_fs"
    assert start.payload["tool"] == "check_construct" and start.payload["args"] == request
    assert end.type == "tool_call_finished" and end.causation_id == start.id
    assert end.payload["result"]["trust"] == "untrusted"
    assert json.loads(end.payload["result"]["content"][0]["text"]) == report


async def test_project_checks_align_only_the_two_registered_fab_chains_from_1n8z(tmp_path):
    raw = (Path(__file__).resolve().parents[3] / "examples/v11/data/1N8Z.fasta").read_bytes()
    lines = raw.decode().splitlines()
    controls = ResearchControls(workspace.init_project(tmp_path))
    source = await _register(controls, raw)
    request = _construct(controls, {"H": lines[5], "L": lines[1]}, source["id"])
    report = await construct_checks.execute(controls, request)
    assert report["checks"]["consistency"]["status"] == "checked"
    assert report["material_version_id"] == source["id"]
    assert "sequence" in report["source_note"].lower()
    assert lines[3][:10] not in json.dumps(report)
    assert report["comparisons"][0]["source"] == source["id"]
    assert {item["status"] for item in report["comparisons"]} == {"match"}


async def test_source_mismatch_and_header_numbering_are_independent_of_ledger_state(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    source = await _register(controls, b">H scheme=Kabat\nQVNSTGW\n>other\nQVNSQGW\n")
    request = _construct(controls, {"H": "QVNSQGW"}, source["id"])
    report = await construct_checks.execute(controls, request)
    assert report["checks"]["consistency"]["status"] == "flagged"
    assert report["comparisons"][0]["status"] == "mismatch"
    assert report["checks"]["numbering"]["status"] == "flagged"
    assert (await construct_checks.execute(controls, request | {"scheme": "Chothia"}))[
        "scheme"
    ] == "Chothia"


async def test_a_different_construct_of_the_same_candidate_is_not_a_source_record(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    request = _construct(controls, {"H": "QVNSQGW"})
    candidate = candidates.snapshot(controls)["candidates"][0]
    view = candidates.apply(
        controls,
        dict(
            op="register_construct",
            prior_revision=request["prior_revision"],
            candidate_id=candidate["id"],
            format="IgG",
            chains={"H": "QVNSQGWEAC"},
            override_reason="Same clone, different format",
        ),
    )
    report = await construct_checks.execute(
        controls, request | {"prior_revision": view["revision"]}
    )
    assert report["checks"]["consistency"]["status"] == "not_checked"
    assert not report["comparisons"]


@pytest.mark.parametrize("change", ["corrupt", "withdrawn", "superseded"])
async def test_bad_or_replaced_source_never_shows_a_match(tmp_path, change):
    controls = ResearchControls(workspace.init_project(tmp_path))
    source = await _register(controls, b">H\nQVNSTGW\n")
    request = _construct(controls, {"H": "QVNSTGW"}, source["id"])
    pid = source["program_id"]
    if change == "corrupt":
        controls.ws.cas().path(source["hash"]).write_bytes(b">H\nQVNSQGW\n")
    elif change == "withdrawn":
        await materials.withdraw(controls, pid, source["id"], "Recalled")
    else:
        sid = await programs.new_session(controls, pid, "Correction")

        async def stream():
            yield b">H\nQVNSQGW\n"

        newer = await artifacts.upload(controls, sid, "new.fasta", Classification.PUBLIC, stream())
        await materials.supersede(controls, pid, source["id"], newer["id"], "New", "Revised")
    request["prior_revision"] = candidates.snapshot(controls)["revision"]
    report = await construct_checks.execute(controls, request)
    assert report["material_version_id"] == source["id"]
    assert report["source_note"] and report["checks"]["consistency"]["status"] == "not_checked"


async def test_partial_scheme_declarations_never_certify_the_other_chain(tmp_path):
    from bioquorum.application import construct_checks

    controls = ResearchControls(workspace.init_project(tmp_path))
    source = await _register(controls, b">H scheme=IMGT\nQQAA\n>L\nTTTT\n")
    request = _construct(controls, {"H": "QQAA", "L": "TTTT"}, source["id"])
    report = await construct_checks.execute(controls, request)
    assert report["checks"]["numbering"]["status"] == "partial"
    assert report["checks"]["consistency"]["status"] == "checked"


async def test_concurrent_ledger_edit_cannot_publish_a_stale_result(tmp_path, monkeypatch):
    from bioquorum.application import construct_checks
    from bioquorum.application.controls import ConflictError
    from bioquorum.tools import construct_checks as handler

    controls = ResearchControls(workspace.init_project(tmp_path))
    command = _construct(controls, {"H": "QQAA"})

    def during_read(*args):
        candidates.apply(
            controls,
            dict(
                op="register_candidate",
                prior_revision=command["prior_revision"],
                name="Other",
                source="Concurrent change",
            ),
        )
        return [], None

    monkeypatch.setattr(handler, "_source", during_read)
    with pytest.raises(ConflictError):
        await construct_checks.execute(controls, command)
    assert list(controls.store.iter_all())[-1].type == "tool_call_failed"
