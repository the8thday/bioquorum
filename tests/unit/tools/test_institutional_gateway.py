"""Mock an authenticated read-only gateway, including failures after a successful page."""

import json

import httpx2
import pytest

from bioquorum.application import institutional_sources as api
from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.connectors.institution import (
    Query,
    Selection,
    SourceConfig,
    gateway_reader,
    read_pages,
)
from bioquorum.core.enums import Classification

pytestmark = pytest.mark.anyio


def config():
    return SourceConfig(
        kind="lims",
        mode="gateway",
        classification=Classification.INTERNAL,
        clearance=Classification.INTERNAL,
        projects=["STUDY-01"],
        endpoint="https://lims.institution.test/api/records",
        credential="env:BQ_FIXTURE_AUTH",
    )


def row():
    return json.loads(api._FIXTURE.read_text())["lims"][0]


async def get(monkeypatch, handler, query=None):
    requests = []

    async def send(request):
        requests.append(request)
        body, status = handler(request, len(requests))

        async def wire():
            yield json.dumps(body).encode()

        return httpx2.Response(status, content=wire())

    monkeypatch.setenv("BQ_FIXTURE_AUTH", "local-test-only-fixture")
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(send), trust_env=False) as client:
        report, snapshots = await read_pages(
            "lims",
            config(),
            query or Query(source_project_id="STUDY-01"),
            gateway_reader(config(), client),
        )
    return report, snapshots, requests


@pytest.mark.parametrize(
    ("failure", "status", "count"),
    [
        ("timeout", "partial", 1),
        ("revoked", "denied", 0),
        ("malformed", "partial", 1),
        ("loop", "partial", 1),
        ("incomplete", "partial", 1),
        ("unknown-retention", "partial", 1),
        ("other-project", "denied", 0),
        ("restricted-locator", "denied", 0),
        ("too-sensitive", "denied", 0),
    ],
)
async def test_explicit_pagination_and_faults(monkeypatch, failure, status, count):
    def send(request, attempt):
        if attempt == 1:
            assert request.method == "GET" and request.url.host == "lims.institution.test"
            assert request.url.params["view"] == "metadata"
            assert request.headers["Authorization"] == "Bearer local-test-only-fixture"
            return {"records": [row()], "complete": True, "next_cursor": "p2"}, 200
        assert request.url.params["cursor"] == "p2"
        if failure == "timeout":
            raise httpx2.ReadTimeout("private gateway details")
        if failure == "revoked":
            return {"details": "private gateway details"}, 403
        if failure == "malformed":
            return {
                "records": [
                    {
                        "record_id": "broken",
                        "locator_export_allowed": True,
                        "retention": "reference",
                    }
                ],
                "complete": True,
                "next_cursor": None,
            }, 200
        if failure == "loop":
            return {"records": [], "complete": True, "next_cursor": "p2"}, 200
        if failure == "incomplete":
            return {"records": [], "complete": False, "next_cursor": None}, 200
        changed = dict(row(), record_id="another")
        changed.update(
            {
                "unknown-retention": {"retention": "unspecified"},
                "other-project": {"source_project_id": "outside"},
                "restricted-locator": {"locator_export_allowed": False},
                "too-sensitive": {"classification": "confidential"},
            }[failure]
        )
        return {"records": [changed], "complete": True, "next_cursor": None}, 200

    result, selected, requests = await get(monkeypatch, send)
    assert result.status == status and len(result.records) == count and selected == []
    assert (
        "local-test-only-fixture" not in result.model_dump_json()
        and "private gateway details" not in result.model_dump_json()
    )
    assert len(requests) == 2


async def test_content_withheld_and_secret_response_filtered(monkeypatch):
    query = Selection(
        source_project_id="STUDY-01", sample_id="S-001", record_id="M-001", revision="r1"
    )
    record = dict(row(), export_allowed=False, text="private source body")

    async def run():
        return await get(
            monkeypatch,
            lambda *_: ({"records": [record], "complete": True, "next_cursor": None}, 200),
            query,
        )

    result, selected, requests = await run()
    assert [r.url.params["view"] for r in requests] == ["metadata"]
    assert (
        result.status == "complete"
        and selected[0].retention == "reference"
        and selected[0].content is None
    )
    assert "private source body" not in result.model_dump_json()
    record.update(export_allowed=True, text="local-test-only-fixture")
    result, selected, _ = await run()
    assert result.status != "complete" and selected == []


async def test_gateway_endpoint_requires_independent_user_mapping(tmp_path, monkeypatch):
    c = ResearchControls(
        workspace.init_project(tmp_path / "project", classification=Classification.INTERNAL)
    )
    user = tmp_path / "user.toml"
    settings = f'''[institutional_gateways.lims]
kind="lims"
classification="internal"
projects=["STUDY-01"]
endpoint="https://lims.institution.test/api/records"
credential="env:BQ_FIXTURE_AUTH"
local_projects=["{c.ws.project_id}"]
'''
    user.write_text(settings)
    monkeypatch.setattr(workspace, "global_config_path", lambda: user)
    c.ws.config["institutional_sources"] = {"lims": {"mode": "gateway"}}
    assert api.sources(c)[0]["mode"] == "gateway"
    c.ws.config["institutional_sources"]["lims"]["endpoint"] = "https://unlisted.invalid"
    with pytest.raises(ValueError):
        api.sources(c)
    c.ws.config["institutional_sources"]["lims"] = {"mode": "gateway"}
    user.write_text(settings.replace(c.ws.project_id, "other-local-project"))
    assert not api.sources(c)


async def test_explicit_user_config_and_stale_selection_are_checked_before_egress(tmp_path):
    ws = workspace.init_project(tmp_path / "project", classification=Classification.INTERNAL)
    mapping = f"""[institutional_gateways.lims]
kind = "lims"
classification = "internal"
projects = ["STUDY-01"]
endpoint = "https://first.institution.test/api/records"
credential = "env:BQ_FIXTURE_AUTH"
local_projects = ["{ws.project_id}"]
"""
    user = tmp_path / "operator.toml"
    user.write_text(mapping)
    (ws.root / "bioquorum.toml").write_text('[institutional_sources.lims]\nmode="gateway"\n')
    c = ResearchControls(workspace.load(ws.root, global_config=user))
    instance = api.sources(c)[0]["source_instance"]
    user.write_text(mapping.replace("first.institution", "second.institution"))
    with pytest.raises(ValueError, match="source instance changed"):
        await api.read_snapshot(
            c, "lims", "STUDY-01", "S-001", "M-001", "r2", expected_source_instance=instance
        )
    assert "S-001" not in json.dumps([e.payload for e in c.store.iter_all()])
    inside = ws.root / "untrusted.toml"
    inside.write_text(mapping)
    denied = ResearchControls(workspace.load(ws.root, global_config=inside))
    with pytest.raises(ValueError, match="user-owned"):
        api.sources(denied)


async def test_selecting_reference_does_not_request_a_snapshot_and_revision_change_discards_bytes(
    monkeypatch,
):
    query = Selection(source_project_id="STUDY-01", sample_id="S-001", record_id="M-001")

    def reply(request, attempt):
        changed = dict(row(), sample_name="Changed unexpectedly") if attempt > 1 else row()
        return {"records": [changed], "complete": True, "next_cursor": None}, 200

    report, found, requests = await get(monkeypatch, reply, query)
    assert [r.url.params["view"] for r in requests] == ["metadata", "snapshot"]
    assert (
        requests[1].url.params["revision"] == "r1"
        and found == []
        and report.status == "unavailable"
    )
    ref = dict(row(), retention="reference", text="never delivered")
    report, found, requests = await get(
        monkeypatch,
        lambda *_: ({"records": [ref], "complete": True, "next_cursor": None}, 200),
        query,
    )
    assert (
        len(requests) == 1
        and requests[0].url.params["view"] == "metadata"
        and found[0].content is None
    )


async def test_authentication_is_never_forwarded_to_a_redirect(monkeypatch):
    monkeypatch.setenv("BQ_FIXTURE_AUTH", "local-test-only-fixture")
    requests = []

    async def redirect(request):
        requests.append(request)
        return httpx2.Response(
            302, headers={"Location": "https://different.institution.test/private"}
        )

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(redirect), follow_redirects=True
    ) as client:
        report, _ = await read_pages(
            "lims", config(), Query(source_project_id="STUDY-01"), gateway_reader(config(), client)
        )
    assert len(requests) == 1 and report.status == "unavailable"
