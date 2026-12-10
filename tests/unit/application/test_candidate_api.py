"""Project-owner candidate commands use the workbench origin and revision checks."""

import httpx2
import pytest

from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.server.app import create_app

pytestmark = pytest.mark.anyio
HOST = "127.0.0.1:8181"
ORIGIN = "http://" + HOST


async def test_candidate_api_records_owner_commands_and_rejects_stale_or_forged_writes(tmp_path):
    workspace.init_project(tmp_path)
    controls = ResearchControls(workspace.load(tmp_path))
    app = create_app(controls, HOST)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as http:
        result = await http.get("/api/candidates")
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert (await http.get("/api/candidates/runs/absent")).status_code == 404
        empty = result.json()
        assert empty["candidates"] == []
        command = {
            "op": "register_candidate",
            "name": "Project clone",
            "source": "Screening notebook",
            "prior_revision": empty["revision"],
        }
        assert (await http.post("/api/candidates", json=command)).status_code == 403
        http.headers["Origin"] = ORIGIN
        for forbidden in ({"actor": "tool"}, {"project_id": "another-project"}):
            assert (await http.post("/api/candidates", json=command | forbidden)).status_code == 400
        saved = await http.post("/api/candidates", json=command)
        assert saved.status_code == 200, saved.text
        (candidate,) = saved.json()["candidates"]
        assert (
            candidate["name"] == "Project clone" and candidate["sequence_status"] == "unsequenced"
        )
        assert (await http.post("/api/candidates", json=command)).status_code == 409
        assert (await http.get("/api/candidates")).json()["revision"] == saved.json()["revision"]


async def test_candidate_detail_resolves_a_merged_id_and_rejects_missing_records(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    app = create_app(controls, HOST)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as http:
        head = None

        async def edit(op, **fields):
            nonlocal head
            saved = await http.post(
                "/api/candidates", json=dict(op=op, prior_revision=head, **fields)
            )
            assert saved.status_code == 200, saved.text
            view = saved.json()
            head = view["revision"]
            return view

        primary = (await edit("register_candidate", name="Primary", source="Study"))["candidates"][
            0
        ]["id"]
        historic = (await edit("register_candidate", name="Partner label", source="Delivery"))[
            "candidates"
        ][-1]["id"]
        await edit("merge", candidate_id=historic, target_id=primary, reason="Same sample")
        result = await http.get(f"/api/candidates/{historic}")
        assert result.status_code == 200
        detail = result.json()
        assert detail["candidate"]["id"] == primary
        assert any(e.get("reason") == "Same sample" for e in detail["history"])
        assert (await http.get("/api/candidates/missing")).status_code == 404


async def test_measured_commands_check_origin_deny_forged_grades_and_return_snapshot(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    app = create_app(controls, HOST)
    route = "/api/candidates/measured"
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as http:
        mapping = dict(
            op="confirm_mapping",
            prior_revision=None,
            template="CRO binding",
            version=1,
            sheet="",
            columns={"candidate": "Clone", "value": "Response"},
            defaults={"property": "titer", "method": "ELISA", "unit": "nM"},
        )
        assert (await http.post(route, json=mapping)).status_code == 403
        http.headers["Origin"] = ORIGIN
        assert (
            await http.post(route, json=mapping | {"evidence_grade": "sourced"})
        ).status_code == 400
        accepted = await http.post(route, json=mapping)
        assert accepted.status_code == 200, accepted.text
        snapshot = accepted.json()["snapshot"]
        assert accepted.headers["cache-control"] == "no-store"
        assert snapshot["mappings"][0]["template"] == "CRO binding"
        assert (await http.get("/api/candidates")).json()["revision"] == snapshot["revision"]
