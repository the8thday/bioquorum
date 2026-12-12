"""Bound revisions and correction semantics to the archived event version."""

import pytest

from bioquorum.core import events as ev
from bioquorum.core.candidates import LedgerRevisionConflictError
from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_text
from bioquorum.core.ids import new_id
from bioquorum.core.refs import DataRef
from bioquorum.storage.rebuild import rebuild
from tests.unit.storage.test_measured_evidence import Study


def assert_replay(s: Study):
    snapshot = s.view()
    rebuild(s.store.db)
    assert s.view() == snapshot


@pytest.mark.parametrize("transfer", [False, True])
def test_property_only_correction_keeps_original_owner_unless_explicitly_transferred(
    store, transfer
):
    s = Study(store)
    s.edit(ev.CandidateRegistered, candidate_id="B", name="B", source="Register")
    pdf, ref = s.material("report.pdf")
    s.report(pdf, ref, "M")
    (measurement,) = s.view()["measurements"]
    s.edit(ev.CandidatesMerged, candidate_id="A", target_id="B", reason="Possible duplicate")
    s.edit(
        ev.MeasuredAttributionReviewed,
        import_id=measurement["import_id"],
        decisions=[
            dict(
                measurement_id="M",
                action="correct",
                property_name="KD human",
                reason="Report verified",
                **({"candidate_id": "B"} if transfer else {}),
            )
        ],
    )
    s.edit(ev.CandidateSplit, candidate_id="A", reason="Separate clones")
    (updated,) = s.view()["measurements"]
    assert updated["candidate_id"] == updated["resolved_id"] == ("B" if transfer else "A")
    assert updated["property_name"] == "KD human"
    assert_replay(s)


def test_legacy_property_correction_preserves_archived_assignment(store):
    s = Study(store)
    s.edit(ev.CandidateRegistered, candidate_id="B", name="B", source="Register")
    pdf, ref = s.material("report.pdf")
    s.report(pdf, ref, "M")
    s.edit(ev.CandidatesMerged, candidate_id="A", target_id="B", reason="Possible duplicate")
    s.edit(
        ev.payload_class("measured_attribution_reviewed", 1),
        import_id=s.view()["measurements"][0]["import_id"],
        decisions=[
            dict(measurement_id="M", action="correct", property_name="KD human", reason="Label")
        ],
    )
    s.edit(ev.CandidateSplit, candidate_id="A", reason="Separate clones")
    assert s.view()["measurements"][0]["candidate_id"] == "B"
    assert_replay(s)


def manual(s: Study):
    pdf, _ = s.material("manual.pdf")
    s.edit(
        ev.CandidateMeasurementRecorded,
        candidate_id="A",
        measurement_id="manual",
        kind="measured",
        property_name="KD",
        value=12,
        unit="nM",
        method="SPR",
        material_version_id=pdf,
        locator="p. 1",
    )
    return pdf


@pytest.mark.parametrize("change", ["material_withdrawn", "material_superseded"])
@pytest.mark.parametrize("legacy", [False, True])
def test_manual_measurement_honors_current_and_archived_material_revisions(store, change, legacy):
    s = Study(store)
    pdf = manual(s)
    before = s.view()["revision"]
    fields = dict(project_id="P", program_id="L", reason="Report withdrawn")
    if change == "material_superseded":
        upload = s.write(
            ev.FileRegistered(
                project_id="P",
                file_id=new_id(),
                filename="new.pdf",
                path="new.pdf",
                ref=DataRef(uri="new.pdf", content_hash=sha256_text("new"), size=3),
                classification=Classification.PUBLIC,
            ),
            session="S",
        )
        fields.update(prior_version_id=pdf, upload_event_id=upload.id, source="Revised report")
    else:
        fields.update(version_id=pdf)
    changed = s.write(ev.payload_class(change, 1 if legacy else None)(**fields))
    decision = dict(candidate_id="A", status="advanced", reason="Decision after review")
    assert s.view()["measurements"][0]["needs_review"]
    if legacy:
        assert s.view()["revision"] == before
    else:
        assert s.view()["revision"] == changed.id
        with pytest.raises(LedgerRevisionConflictError):
            s.write(
                ev.CandidateStatusChanged.model_validate(
                    dict(project_id="P", prior_revision=before, **decision)
                )
            )
    s.edit(ev.CandidateStatusChanged, **decision)
    assert s.view()["candidates"][0]["status"] == "advanced"
    assert_replay(s)


def test_unrelated_material_change_does_not_stale_the_ledger(store):
    s = Study(store)
    manual(s)
    other, _ = s.material("unrelated.pdf")
    before = s.view()
    s.write(
        ev.MaterialWithdrawn(project_id="P", program_id="L", version_id=other, reason="Replaced")
    )
    assert s.view() == before
    assert_replay(s)


@pytest.mark.parametrize("legacy", [False, True])
def test_institutional_revision_also_checks_manual_evidence(store, legacy):
    from tests.unit.storage.test_institutional_materials import revision

    s = Study(store)
    first = s.write(revision(1).model_copy(update={"program_id": "L"}))
    s.edit(
        ev.CandidateMeasurementRecorded,
        candidate_id="A",
        measurement_id="m",
        kind="measured",
        property_name="Mass",
        value=3,
        unit="mg",
        method="Reported",
        material_version_id=first.id,
        locator="A1",
    )
    before = s.view()["revision"]
    updated = revision(2, prior=first.id).model_copy(update={"program_id": "L"})
    cls = ev.payload_class("institutional_revision_imported", 1 if legacy else None)
    second = s.write(cls.model_validate(updated.model_dump()))
    assert s.view()["revision"] == (before if legacy else second.id)
    assert s.view()["measurements"][0]["needs_review"]
    s.edit(ev.CandidateStatusChanged, candidate_id="A", status="paused", reason="Revision")
    assert_replay(s)


def test_current_reports_can_be_checked_again_after_property_correction(store):
    s = Study(store)
    reports = {}
    for name, method in [("left", "SPR"), ("right", "BLI")]:
        pdf, ref = s.material(f"{name}.pdf")
        reports[name] = pdf
        s.report(pdf, ref, name, method=method)

    def agree():
        s.edit(
            ev.MeasuredAgreementChecked,
            measurement_id="left",
            other_measurement_id="right",
            tolerance=1,
            tolerance_unit="nM",
            orthogonal_reason="Matched independent methods",
        )

    agree()
    for row in s.view()["measurements"]:
        s.edit(
            ev.MeasuredAttributionReviewed,
            import_id=row["import_id"],
            decisions=[
                dict(
                    measurement_id=row["id"],
                    action="correct",
                    property_name="KD human",
                    reason="Corrected target",
                )
            ],
        )
    assert all(m["needs_review"] and m["can_check_evidence"] for m in s.view()["measurements"])
    agree()
    assert all(
        not m["needs_review"] and m["evidence_grade"] == "independently_concordant"
        for m in s.view()["measurements"]
    )
    s.write(
        ev.MaterialWithdrawn(
            project_id="P", program_id="L", version_id=reports["left"], reason="Report invalid"
        )
    )
    assert all(m["needs_review"] and not m["can_check_evidence"] for m in s.view()["measurements"])
    assert_replay(s)
