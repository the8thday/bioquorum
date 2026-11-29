"""Institutional-source search, selection and refresh via the local workbench."""

import httpx2
import pytest

from bioquorum.application.controls import ResearchControls
from bioquorum.application.workspace import init_project
from bioquorum.core.enums import Classification
from bioquorum.server.app import create_app


@pytest.mark.anyio
async def test_explicit_source_selection_stays_in_its_line_and_scope(tmp_path):
    ws = init_project(tmp_path, classification=Classification.INTERNAL)
    ws.config["institutional_sources"] = {
        source: {
            "kind": kind,
            "mode": "fixture",
            "classification": "internal",
            "projects": ["STUDY-01"],
        }
        for source, kind in (("labdb", "database"), ("lims", "lims"), ("eln", "eln"))
    }
    controls = ResearchControls(ws)
    origin = "http://127.0.0.1:8181"
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(controls, "127.0.0.1:8181")),
        headers={"Origin": origin},
        base_url=origin,
    ) as client:
        sid = controls.new_session("Review imported measurements")
        line = (await client.post("/api/programs", json={"name": "Assay revision"})).json()["id"]
        base = f"/api/programs/{line}"
        assert (await client.post(base + "/sessions", json={"session_id": sid})).is_success
        sources = "/api/institutional-sources"
        index = await client.get(sources)
        assert index.status_code == 200
        assert {s["source_id"] for s in index.json()["sources"]} == {"labdb", "lims", "eln"}
        instance = next(
            s["source_instance"] for s in index.json()["sources"] if s["source_id"] == "lims"
        )
        query = {"source_instance": instance, "source_project_id": "STUDY-01", "sample_id": "S-001"}
        wrong = await client.post(
            sources + "/lims/search", json={**query, "source_instance": "other"}
        )
        assert wrong.status_code == 400
        rows = await client.post(sources + "/lims/search", json=query)
        assert rows.json()["status"] == "complete", rows.text
        assert {r["sample_id"] for r in rows.json()["records"]} == {"S-001"}
        assert rows.headers["cache-control"] == "no-store"
        address = base + "/institutional-sources/lims/import"
        choice = {**query, "record_id": "M-001", "revision": "r1"}
        assert (
            await client.post(address, json={**choice, "content": "Untrusted browser bytes"})
        ).status_code == 400
        stale = await client.post(address, json={**choice, "source_instance": "old"})
        assert stale.status_code == 400
        assert (await client.get(base + "/materials")).json()["versions"] == []
        saved = await client.post(address, json=choice)
        assert saved.is_success, saved.text
        assert (await client.post(address, json=choice)).is_success
        catalog = (await client.get(base + "/materials")).json()["versions"]
        assert len(catalog) == 1
        assert (await client.post(address, json={**choice, "revision": "r2"})).is_success
        assert len((await client.get(base + "/materials")).json()["versions"]) == 2
        assert (await client.post(address, json={**choice, "revision": "r3"})).is_success
        catalog = (await client.get(base + "/materials")).json()["versions"]
        assert any(row["status"] == "withdrawn" for row in catalog)
        assert (await client.post(base + "/close", json={})).is_success
        assert not (await client.post(address, json=choice)).is_success
