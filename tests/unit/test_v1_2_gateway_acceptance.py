import json
import shutil
from pathlib import Path

import pytest
from evals import v1_2_gateway_acceptance as acceptance
from pydantic import ValidationError

from bioquorum.application import institutional_sources, programs, workspace
from bioquorum.application.controls import ResearchControls

FIXTURES = Path(__file__).resolve().parents[2] / "examples/v1.2/bioquorum.toml"
PLAN = {
    "source": "lims",
    "source_project": "STUDY-01",
    "sample": "S-001",
    "record": "M-001",
    "min_pages": 2,
    "empty_sample": "ABSENT",
    "revisions": [
        {"revision": "r1", "expected": "snapshot"},
        {"revision": "r2", "expected": "snapshot"},
        {"revision": "r3", "expected": "withdrawn"},
    ],
}


@pytest.fixture
def controls(tmp_path):
    workspace.init_project(tmp_path)
    shutil.copyfile(FIXTURES, tmp_path / workspace.CONFIG_FILE)
    return ResearchControls(workspace.load(tmp_path, global_config=tmp_path / "no-config"))


@pytest.mark.anyio
async def test_fixture_chain_and_local_export_are_rehearsed_with_redacted_report(controls):
    report = await acceptance.run(controls, acceptance.Plan.model_validate(PLAN), "fixture")
    for name in (
        "selected_records",
        "pagination",
        "empty_lookup",
        "repeat_import",
        "correction",
        "withdrawal",
        "local_export",
    ):
        assert report["checks"][name] == "passed"
    for name in ("expected_denial", "institutional_revocation", "recipient_approval"):
        assert report["checks"][name] == "not_tested"
    assert report["observed_mode"] == "fixture"
    assert report["institutional_signoff"] == "pending"
    assert not any(s in json.dumps(report) for s in ("M-001", "STUDY-01", "S-001", "ng/mL"))


@pytest.mark.anyio
async def test_reference_only_export_and_optional_checks(controls):
    plan = acceptance.Plan(
        source="eln",
        source_project="STUDY-01",
        sample="S-001",
        record="NOTE-001",
        revisions=[acceptance.Revision(revision="r1", expected="reference")],
    )
    checks = (await acceptance.run(controls, plan, "fixture"))["checks"]
    assert checks["reference_only"] == checks["local_export"] == "passed"
    assert checks["pagination"] == checks["withdrawal"] == "not_tested"


@pytest.mark.anyio
async def test_mode_mismatch_precedes_network_and_case_creation(controls, monkeypatch):
    async def forbidden(*args, **kwargs):
        pytest.fail("A mismatched source was contacted")

    monkeypatch.setattr(institutional_sources, "search", forbidden)
    report = await acceptance.run(controls, acceptance.Plan.model_validate(PLAN), "gateway")
    assert report["checks"]["source_configuration"] == "failed"
    assert report["checks"]["selected_records"] == "not_tested"
    assert not programs.list_programs(controls)


@pytest.mark.anyio
async def test_incomplete_listing_cannot_support_import_or_report_data(controls, monkeypatch):
    async def partial(*args, **kwargs):
        return {"status": "partial", "reason": "sensitive-local-reason", "records": [], "pages": 2}

    monkeypatch.setattr(institutional_sources, "search", partial)
    report = await acceptance.run(controls, acceptance.Plan.model_validate(PLAN), "fixture")
    assert report["checks"]["selected_records"] == "failed"
    assert report["checks"]["local_export"] == "not_tested"
    assert "sensitive-local-reason" not in json.dumps(report)
    assert not programs.list_programs(controls)


def test_duplicate_revisions_rejected():
    with pytest.raises(ValidationError):
        acceptance.Plan.model_validate({**PLAN, "revisions": [PLAN["revisions"][0]] * 2})


@pytest.mark.anyio
@pytest.mark.parametrize(
    "status, expected", [("complete", "failed"), ("unavailable", "failed"), ("denied", "passed")]
)
async def test_denial_probe_requires_explicit_denial(controls, monkeypatch, status, expected):
    original = institutional_sources.search
    plan = acceptance.Plan.model_validate({**PLAN, "denied_sample": "NO-ACCESS"})

    async def probe(c, source, project, sample, *, expected_source_instance):
        assert expected_source_instance == "fixture:v1:lims"
        if sample == "NO-ACCESS":
            return {"status": status, "pages": 0, "records": []}
        return await original(
            c, source, project, sample, expected_source_instance=expected_source_instance
        )

    monkeypatch.setattr(institutional_sources, "search", probe)
    report = await acceptance.run(controls, plan, "fixture")
    assert report["checks"]["expected_denial"] == expected
    assert report["checks"]["institutional_revocation"] == "not_tested"
    if expected == "failed":
        assert not programs.list_programs(controls)


@pytest.mark.anyio
async def test_import_error_retains_safe_stage_only(controls, monkeypatch):
    async def rejected(*args, **kwargs):
        raise ValueError("secret identifiers from source")

    monkeypatch.setattr(acceptance.source_materials, "import_record", rejected)
    report = await acceptance.run(controls, acceptance.Plan.model_validate(PLAN), "fixture")
    assert report["checks"]["import_revisions"] == "failed"
    assert report["checks"]["repeat_import"] == "not_tested"
    assert report["checks"]["local_export"] == "not_tested"
    assert "secret identifiers" not in json.dumps(report)


@pytest.mark.anyio
async def test_withdrawal_without_predecessor_only_checks_tombstone(controls):
    plan = acceptance.Plan.model_validate({**PLAN, "revisions": PLAN["revisions"][-1:]})
    checks = (await acceptance.run(controls, plan, "fixture"))["checks"]
    assert checks["import_revisions"] == "passed"
    assert checks["withdrawal"] == "not_tested"


@pytest.mark.anyio
async def test_broken_predecessor_status_fails_the_transition(controls, monkeypatch):
    from bioquorum.application import materials

    original = materials.catalog

    def wrong_status(c, pid):
        rows = original(c, pid)
        for row in rows:
            if row["version"] <= 2:
                row["status"] = "active"
        return rows

    monkeypatch.setattr(materials, "catalog", wrong_status)
    checks = (await acceptance.run(controls, acceptance.Plan.model_validate(PLAN), "fixture"))[
        "checks"
    ]
    assert checks["correction"] == checks["withdrawal"] == "failed"


@pytest.mark.anyio
@pytest.mark.parametrize("busy", ["active_session", "archived_session", "research_line"])
async def test_existing_studies_are_not_used_as_acceptance_projects(controls, busy, monkeypatch):
    if busy == "research_line":
        await programs.create(controls, "Original research")
    else:
        sid = controls.new_session("Original research")
        if busy == "archived_session":
            controls.archive(sid)
    before = [e.id for e in controls.store.iter_all()]

    async def forbidden(*args, **kwargs):
        pytest.fail("Contacted a source in a populated research project")

    monkeypatch.setattr(institutional_sources, "search", forbidden)
    checks = (await acceptance.run(controls, acceptance.Plan.model_validate(PLAN), "fixture"))[
        "checks"
    ]
    assert checks["acceptance_project"] == "failed"
    assert [e.id for e in controls.store.iter_all()] == before


@pytest.mark.anyio
async def test_repeat_fixture_allowed_but_gateway_cannot_reuse_fixture_study(controls):
    plan = acceptance.Plan.model_validate(PLAN)
    assert (await acceptance.run(controls, plan, "fixture"))["checks"]["local_export"] == "passed"
    assert (await acceptance.run(controls, plan, "fixture"))["checks"]["local_export"] == "passed"
    before = [e.id for e in controls.store.iter_all()]
    assert (await acceptance.run(controls, plan, "gateway"))["checks"][
        "acceptance_project"
    ] == "failed"
    assert [e.id for e in controls.store.iter_all()] == before
