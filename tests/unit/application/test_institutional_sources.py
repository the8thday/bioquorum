import json

import pytest

from bioquorum.application import institutional_sources as api
from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification

pytestmark = pytest.mark.anyio


def setup(tmp_path, classification=Classification.INTERNAL):
    c = ResearchControls(workspace.init_project(tmp_path, classification=classification))
    c.ws.config["institutional_sources"] = {
        alias: {
            "kind": kind,
            "classification": "internal",
            "mode": "fixture",
            "projects": ["STUDY-01"],
        }
        for alias, kind in (("labdb", "database"), ("lims", "lims"), ("eln", "eln"))
    }
    return c


async def test_fixture_search_and_selected_bytes(tmp_path):
    c = setup(tmp_path)
    assert len(api.sources(c)) == 3
    result = await api.search(c, "labdb", "STUDY-01")
    assert result["status"] == "complete" and result["pages"] == 2
    assert {r["sample_name"] for r in result["records"]} == {"Tube A"}
    assert {r["sample_id"] for r in result["records"]} == {"S-001", "S-002"}
    empty = await api.search(c, "labdb", "STUDY-01", "ABSENT")
    assert empty["status"] == "complete" and empty["records"] == []
    snap = await api.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001", "r1")
    assert snap.content and snap.filename and snap.revision_seq == 1
    newer = await api.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001", "r2")
    assert newer.content and b"verified" in newer.content and b"preliminary" in snap.content
    withdrawn = await api.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001")
    assert withdrawn.status == "withdrawn" and not withdrawn.content
    ref = await api.read_snapshot(c, "eln", "STUDY-01", "S-001", "NOTE-001", "r1")
    assert ref.retention == "reference" and ref.content is None and not ref.filename
    events = json.dumps([e.payload for e in c.store.iter_all()])
    assert "NEVER-PERSIST-ELN" not in events and snap.content.decode().strip() not in events
    assert "institutional_search" in events and "institutional_read" in events


@pytest.mark.parametrize("classification", [Classification.PUBLIC, Classification.CONFIDENTIAL])
async def test_classification_denial_does_not_persist_query(tmp_path, classification):
    c = setup(tmp_path, classification)
    with pytest.raises(ValueError):
        await api.search(c, "lims", "STUDY-01", "private-sample-id")
    assert "private-sample-id" not in json.dumps([e.payload for e in c.store.iter_all()])


async def test_scope_and_revocation(tmp_path):
    c = setup(tmp_path)
    with pytest.raises(ValueError):
        await api.search(c, "lims", "outside-study", "private-sample-id")
    c.ws.config["permissions"] = {"revoked": [["connector", "institution:lims"]]}
    with pytest.raises(ValueError):
        await api.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001", "r1")
    assert not c.store.read(None, types=["tool_call_requested", "institutional_read_authorized"])


async def test_revocation_between_locator_and_body_ends_the_read(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager

    from bioquorum.connectors.institution import fixture_reader
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor

    c = setup(tmp_path)
    received = []

    @asynccontextmanager
    async def reader(cfg, _proxy):
        real = fixture_reader(json.loads(api._FIXTURE.read_text())[cfg.kind])

        async def read(params):
            received.append(params["view"])
            result = await real(params)
            c.store.append(
                ev.ProjectSettingsChanged(
                    project_id=c.ws.project_id,
                    prior_revision=None,
                    patch={"permissions": {"revoked": [["connector", "institution:lims"]]}},
                ),
                session_id=None,
                actor=Actor.USER,
            )
            return result

        yield read

    monkeypatch.setattr(api, "_reader", reader)
    with pytest.raises(ValueError, match="Access denied"):
        await api.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001", "r2")
    assert received == ["metadata"]


@pytest.mark.parametrize("phase", ["response", "retention"])
async def test_revoked_snapshot_is_never_retained(tmp_path, monkeypatch, phase):
    from contextlib import asynccontextmanager

    from bioquorum.application import programs, settings, source_materials
    from bioquorum.connectors.institution import fixture_reader
    from bioquorum.core.hashing import sha256_bytes

    c = setup(tmp_path)
    pid = (await programs.create(c, "Study"))["id"]
    other = ResearchControls(workspace.load(tmp_path))
    other.ws.config["institutional_sources"] = c.ws.config["institutional_sources"]
    control = await api.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001", "r1")
    assert control.content
    digest = sha256_bytes(control.content)

    def revoke():
        settings.save(
            other,
            settings.SettingsEdit(
                revision=None,
                patch={"permissions": {"revoked": [["connector", "institution:lims"]]}},
            ),
        )

    @asynccontextmanager
    async def reader(cfg, _proxy):
        real = fixture_reader(json.loads(api._FIXTURE.read_text())[cfg.kind])

        async def read(params):
            result = await real(params)
            if params["view"] == "snapshot" and phase == "response":
                revoke()
            return result

        yield read

    invoke_project = source_materials.invoke_project

    async def paused(*args):
        if phase == "retention":
            revoke()
        return await invoke_project(*args)

    monkeypatch.setattr(api, "_reader", reader)
    monkeypatch.setattr(source_materials, "invoke_project", paused)
    with pytest.raises(ValueError, match="Access denied"):
        await source_materials.import_record(c, pid, "lims", "STUDY-01", "S-001", "M-001", "r1")
    assert not c.store.read(None, types=["institutional_revision_imported"])
    assert not c.ws.cas().has(digest) and not list(tmp_path.glob("institution-*"))
