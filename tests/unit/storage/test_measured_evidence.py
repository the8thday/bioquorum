"""Measured grades must be reconstructible from independent, project-owned records."""

import pytest

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, PermissionClass
from bioquorum.core.hashing import code_hash, sha256_text
from bioquorum.core.ids import new_id
from bioquorum.core.refs import DataRef, NamedValue, VerifiedReduction
from bioquorum.storage.candidates import ledger, revision
from bioquorum.storage.rebuild import rebuild


class Study:
    def __init__(self, store):
        self.store = store
        self.write(ev.ProjectCreated(project_id="P", name="Study", root_dir="."))
        self.write(ev.SessionCreated(project_id="P", title="Results"), session="S")
        self.write(ev.ProgramCreated(project_id="P", program_id="L", name="Line"))
        self.edit(ev.CandidateRegistered, candidate_id="A", name="Clone A", source="Notebook")

    def write(self, payload, actor=Actor.USER, session=None, cause=None):
        return self.store.append(payload, actor=actor, session_id=session, causation_id=cause)

    def edit(self, cls, **data):
        return self.write(cls(project_id="P", prior_revision=revision(self.store.db, "P"), **data))

    def view(self):
        return ledger(self.store.db, "P")

    def material(self, name):
        ref = DataRef(uri=name, content_hash=sha256_text(name), size=25)
        upload = self.write(
            ev.FileRegistered(
                project_id="P",
                file_id=new_id(),
                filename=name,
                path=name,
                ref=ref,
                classification=Classification.PUBLIC,
            ),
            session="S",
        )
        version = self.write(
            ev.MaterialRegistered(
                project_id="P",
                program_id="L",
                upload_event_id=upload.id,
                kind="experimental_data",
                source="Fixture",
            )
        ).id
        return version, ref

    def report(
        self,
        version,
        ref,
        mid,
        *,
        mode="pdf",
        actor=Actor.TOOL,
        tool="verify_measured_pdf",
        **changes,
    ):
        request = self.write(
            ev.ToolCallRequested(
                call_id=new_id(),
                tool=tool,
                permission=PermissionClass.WRITE_FS,
                args={"material_version_id": version},
            )
        )
        row = dict(
            measurement_id=mid,
            candidate_id="A",
            property_name="Affinity",
            value=12,
            unit="nM",
            conditions="pH 7.4",
            method="SPR",
            locator="p. 1",
            page=1,
            quote="KD = 12 nM",
        )
        row.update(changes)
        return self.write(
            ev.MeasuredReportImported.model_validate(
                dict(
                    project_id="P",
                    prior_revision=revision(self.store.db, "P"),
                    import_id=new_id(),
                    source_hash=ref.content_hash,
                    material_version_id=version,
                    mode=mode,
                    rows=[row],
                )
            ),
            actor=actor,
            cause=request.id,
        )

    def run(
        self,
        raw,
        value: float | int = 12,
        unit="nM",
        synthetic=False,
        paths=(),
        verified=False,
        legacy=False,
    ):
        rid = new_id()
        output = NamedValue(name="kd", value=value, unit=unit)
        code = "read_measurement()"
        proof = None
        if verified:
            paths = [raw.uri]
            code = f"import pandas as pd\nd = pd.read_csv({raw.uri!r})\nbq.value('kd', d['affinity'].mean(), unit={unit!r})"
            proof = VerifiedReduction(
                input_path=raw.uri,
                input_hash=raw.content_hash,
                code_hash=code_hash(code),
                operation="mean",
                column="affinity",
                rows=2,
                output=output,
            )
        self.write(
            ev.RunStarted(
                run_id=rid,
                kernel_id="k",
                code=code,
                code_hash=code_hash(code),
                inputs=[raw],
                input_paths=list(paths),
                synthetic=synthetic,
            ),
            session="S",
            actor=Actor.TOOL,
        )
        self.write(
            ev.RunFinishedV1(run_id=rid, run_key="key", values=[output])
            if legacy
            else ev.RunFinished(run_id=rid, run_key="key", values=[output], reduction=proof),
            session="S",
            actor=Actor.TOOL,
        )
        return rid


def test_legacy_manual_and_predictions_have_no_verified_source_grade(store):
    s = Study(store)
    version, _ = s.material("report.pdf")
    for kind in ("measured", "computed", "predicted"):
        s.edit(
            ev.CandidateMeasurementRecorded,
            candidate_id="A",
            measurement_id=kind,
            material_version_id=version,
            property_name="Affinity",
            value=12,
            unit="nM",
            method="SPR",
            kind=kind,
            locator="p.1",
        )
    assert [m["evidence_grade"] for m in s.view()["measurements"]] == ["unsourced", None, None]


def test_grade_follows_verified_report_raw_inputs_and_independent_source(store):
    s = Study(store)
    pdf, ref = s.material("first.pdf")
    raw, raw_ref = s.material("raw.csv")
    second, other_ref = s.material("second.pdf")
    s.report(pdf, ref, "M")
    s.report(second, other_ref, "N", method="BLI")
    m, n = s.view()["measurements"]
    assert m["evidence_grade"] == "sourced" and m["attribution_status"] == "pending"
    with pytest.raises(ValueError):
        s.edit(
            ev.MeasuredAgreementChecked,
            measurement_id="M",
            other_measurement_id="N",
            tolerance=1,
            tolerance_unit="nM",
        )
    s.edit(
        ev.MeasuredAttributionReviewed,
        import_id=m["import_id"],
        decisions=[{"measurement_id": "M", "action": "confirm"}],
    )
    assert s.view()["measurements"][0]["evidence_grade"] == "sourced"

    def recalc(run):
        s.edit(
            ev.MeasuredRecalculationLinked,
            measurement_id="M",
            raw_material_version_id=raw,
            run_id=run,
            value_name="kd",
            tolerance=0.1,
            tolerance_unit="nM",
        )

    for run in (s.run(ref), s.run(raw_ref, unit="unknown"), s.run(raw_ref, synthetic=True)):
        with pytest.raises(ValueError):
            recalc(run)
    recalc(s.run(raw_ref, value=0.012, unit="uM", verified=True))
    assert s.view()["measurements"][0]["evidence_grade"] == "recomputable"
    s.edit(
        ev.MeasuredAgreementChecked,
        measurement_id="M",
        other_measurement_id="N",
        tolerance=1,
        tolerance_unit="nM",
        orthogonal_reason="Distinct assays reviewed on matched material",
    )
    assert [r["evidence_grade"] for r in s.view()["measurements"]] == [
        "independently_concordant"
    ] * 2
    s.write(
        ev.MaterialWithdrawn(
            project_id="P", program_id="L", version_id=second, reason="Label error"
        )
    )
    m, n = s.view()["measurements"]
    assert m["needs_review"] and n["needs_review"]
    assert m["evidence_grade"] == "recomputable"
    s.write(
        ev.MaterialWithdrawn(project_id="P", program_id="L", version_id=raw, reason="Raw revision")
    )
    assert s.view()["measurements"][0]["evidence_grade"] == "sourced"
    view = s.view()
    rebuild(store.db)
    assert s.view() == view


def test_batch_review_is_atomic_and_correction_invalidates_old_agreement(store):
    s = Study(store)
    v, r = s.material("A.pdf")
    w, t = s.material("B.pdf")
    s.report(v, r, "left")
    s.report(w, t, "right", method="BLI")
    s.edit(
        ev.MeasuredAgreementChecked,
        measurement_id="left",
        other_measurement_id="right",
        tolerance=1,
        tolerance_unit="nM",
        orthogonal_reason="Matched orthogonal assays",
    )
    left, right = s.view()["measurements"]
    with pytest.raises(ValueError):
        s.edit(
            ev.MeasuredAttributionReviewed,
            import_id=left["import_id"],
            decisions=[
                {"measurement_id": "left", "action": "confirm"},
                {"measurement_id": "right", "action": "confirm"},
            ],
        )
    assert s.view()["measurements"][0]["attribution_status"] == "pending"
    s.edit(
        ev.MeasuredAttributionReviewed,
        import_id=left["import_id"],
        decisions=[
            {
                "measurement_id": "left",
                "action": "correct",
                "candidate_id": "A",
                "property_name": "Off rate",
                "reason": "Wrong property",
            }
        ],
    )
    assert all(r["evidence_grade"] == "sourced" for r in s.view()["measurements"])
    s.edit(
        ev.MeasuredAttributionReviewed,
        import_id=right["import_id"],
        decisions=[{"measurement_id": "right", "action": "exclude", "reason": "Blank control"}],
    )
    assert s.view()["measurements"][1]["attribution_status"] == "excluded"


def test_import_sources_actor_and_same_cell_retries(store):
    s = Study(store)
    v, ref = s.material("A.pdf")
    with pytest.raises(ValueError):
        s.report(v, ref, "M", actor=Actor.USER)
    with pytest.raises(ValueError):
        s.report(v, ref, "M", tool="record_measurement")
    s.report(v, ref, "M")
    with pytest.raises(ValueError):
        s.report(v, ref, "also-M")
    assert len(s.view()["measurements"]) == 1


def test_table_mapping_versions_scan_and_manual_entries_remain_distinct(store):
    s = Study(store)
    version, ref = s.material("results.csv")
    mapping = dict(
        template="SPR delivery",
        columns={"candidate": "Clone", "value": "KD"},
        defaults={"property": "KD", "unit": "nM", "method": "SPR"},
    )
    s.edit(ev.MeasuredMappingConfirmed, mapping_id="v1", version=1, **mapping)
    with pytest.raises(ValueError):
        s.edit(ev.MeasuredMappingConfirmed, mapping_id="another", version=1, **mapping)
    row = dict(
        measurement_id="first",
        candidate_id="A",
        property_name="KD",
        value=12,
        unit="nM",
        method="SPR",
        locator="CSV!B2",
    )

    def table_import(mapping_id, mid):
        request = s.write(
            ev.ToolCallRequested(
                call_id=new_id(),
                tool="import_measured_table",
                permission=PermissionClass.WRITE_FS,
                args={"material_version_id": version, "mapping_id": mapping_id},
            )
        )
        return s.write(
            ev.MeasuredReportImported.model_validate(
                dict(
                    project_id="P",
                    prior_revision=revision(store.db, "P"),
                    import_id=new_id(),
                    material_version_id=version,
                    source_hash=ref.content_hash,
                    mode="table",
                    mapping_id=mapping_id,
                    rows=[{**row, "measurement_id": mid}],
                )
            ),
            actor=Actor.TOOL,
            cause=request.id,
        )

    table_import("v1", "first")
    with pytest.raises(ValueError):
        table_import("v1", "repeated")
    s.edit(ev.MeasuredMappingConfirmed, mapping_id="v2", version=2, **mapping)
    table_import("v2", "new")
    scan, scan_ref = s.material("scan.pdf")
    s.report(
        scan,
        scan_ref,
        "scan",
        mode="scan",
        tool="record_measured_scan",
        page=None,
        quote=None,
        locator="no extractable text",
    )
    assert [
        (r["mapping_id"], r["evidence_grade"], r["attribution_status"])
        for r in s.view()["measurements"]
    ] == [
        ("v1", "sourced", "confirmed"),
        ("v2", "sourced", "confirmed"),
        (None, "unsourced", "confirmed"),
    ]
    view = s.view()
    rebuild(store.db)
    assert s.view() == view


def test_distinct_batch_requires_distinct_preparation_and_matching_conditions(store):
    s = Study(store)
    x, _ = s.material("preparation-1.csv")
    y, _ = s.material("preparation-2.csv")
    for name, ver, bid in [("Lot X", x, "X"), ("LOT X", x, "Y"), ("Lot Z", y, "Z")]:
        s.edit(
            ev.BatchRegistered, candidate_id="A", batch_id=bid, name=name, material_version_id=ver
        )
    for bid in ("X", "Y", "Z"):
        p, r = s.material(f"{bid}.pdf")
        s.report(
            p, r, bid, batch_id=bid, method="Surface plasmon resonance" if bid == "Y" else "SPR"
        )

    def compare(other, **overrides):
        s.edit(
            ev.MeasuredAgreementChecked,
            measurement_id="X",
            other_measurement_id=other,
            tolerance=0,
            tolerance_unit="nM",
            **overrides,
        )

    with pytest.raises(ValueError):
        compare("Y", orthogonal_reason="Same method, different spelling")
    compare("Z")
    p, r = s.material("other.pdf")
    s.report(p, r, "other", batch_id="Z", conditions="pH 4.5")
    with pytest.raises(ValueError):
        compare("other")
    assert [v["evidence_grade"] for v in s.view()["measurements"]] == [
        "independently_concordant",
        "sourced",
        "independently_concordant",
        "sourced",
    ]


def test_report_correction_advances_revision_and_stale_decision_is_atomic(store):
    s = Study(store)
    pdf, ref = s.material("v1.pdf")
    imported = s.report(pdf, ref, "M")
    v2 = DataRef(uri="v2.pdf", content_hash=sha256_text("revised"), size=50)
    upload = s.write(
        ev.FileRegistered(
            project_id="P",
            file_id=new_id(),
            filename="v2.pdf",
            path="v2.pdf",
            ref=v2,
            classification=Classification.PUBLIC,
        ),
        session="S",
    )
    updated = s.write(
        ev.MaterialSuperseded(
            project_id="P",
            program_id="L",
            prior_version_id=pdf,
            upload_event_id=upload.id,
            source="Vendor",
            reason="A column was shifted",
        )
    )
    assert revision(store.db, "P") == updated.id
    (m,) = s.view()["measurements"]
    assert m["needs_review"] and m["dependency_material_ids"] == [pdf]
    with pytest.raises(ValueError):
        s.write(
            ev.MeasuredAttributionReviewed.model_validate(
                dict(
                    project_id="P",
                    prior_revision=imported.id,
                    import_id=m["import_id"],
                    decisions=[dict(measurement_id="M", action="confirm")],
                )
            )
        )
    assert s.view()["measurements"][0]["attribution_status"] == "pending"


def test_split_after_a_cross_identity_agreement_rechecks_the_original_owners(store):
    s = Study(store)
    s.edit(ev.CandidateRegistered, candidate_id="B", name="B", source="CRO")
    v, r = s.material("left.pdf")
    w, t = s.material("right.pdf")
    s.report(v, r, "M", candidate_id="A")
    s.report(w, t, "N", candidate_id="B", method="BLI")
    s.edit(ev.CandidatesMerged, candidate_id="A", target_id="B", reason="Reported duplicate")
    s.edit(
        ev.MeasuredAgreementChecked,
        measurement_id="M",
        other_measurement_id="N",
        tolerance=1,
        tolerance_unit="nM",
        orthogonal_reason="Independent assays",
    )
    assert s.view()["measurements"][0]["evidence_grade"] == "independently_concordant"
    s.edit(ev.CandidateSplit, candidate_id="A", reason="Clones differ")
    assert all(
        m["evidence_grade"] == "sourced" and m["needs_review"] for m in s.view()["measurements"]
    )


def test_unsourced_rows_and_disagreement_do_not_earn_a_higher_grade(store):
    s = Study(store)
    v, r = s.material("one.pdf")
    raw, ref = s.material("raw.csv")
    s.report(v, r, "M")
    s.edit(
        ev.MeasuredRecalculationLinked,
        measurement_id="M",
        raw_material_version_id=raw,
        run_id=s.run(ref, value=200),
        value_name="kd",
        tolerance=0,
        tolerance_unit="pM",
    )
    m = s.view()["measurements"][0]
    assert m["evidence_grade"] == "sourced" and m["recalculations"][0]["matched"] is False
    s.edit(
        ev.CandidateMeasurementRecorded,
        candidate_id="A",
        measurement_id="manual",
        kind="measured",
        property_name="Affinity",
        value=12,
        unit="nM",
        method="BLI",
        conditions="pH 7.4",
        material_version_id=raw,
        locator="Table A3",
    )
    with pytest.raises(ValueError):
        s.edit(
            ev.MeasuredRecalculationLinked,
            measurement_id="manual",
            raw_material_version_id=v,
            run_id=s.run(r),
            value_name="kd",
            tolerance=0,
            tolerance_unit="nM",
        )


def test_agreement_is_invalidated_if_both_reports_later_trace_to_shared_raw_bytes(store):
    s = Study(store)
    v, r = s.material("left.pdf")
    w, t = s.material("right.pdf")
    raw, data = s.material("raw.csv")
    s.report(v, r, "M")
    s.report(w, t, "N", method="BLI")
    s.edit(
        ev.MeasuredAgreementChecked,
        measurement_id="M",
        other_measurement_id="N",
        tolerance=0,
        tolerance_unit="nM",
        orthogonal_reason="Assays described as independent",
    )
    for mid in ("M", "N"):
        s.edit(
            ev.MeasuredRecalculationLinked,
            measurement_id=mid,
            raw_material_version_id=raw,
            run_id=s.run(data, verified=True),
            value_name="kd",
            tolerance=0,
            tolerance_unit="nM",
        )
    assert all(
        m["needs_review"] and m["evidence_grade"] == "recomputable"
        for m in s.view()["measurements"]
    )


def test_same_bytes_from_another_line_are_not_a_recalculation_source(store):
    s = Study(store)
    s.write(ev.ProgramCreated(project_id="P", program_id="Q", name="Another line"))
    s.write(ev.SessionCreated(project_id="P", title="Second session"), session="T")
    s.write(ev.SessionAttached(project_id="P", program_id="L", session_id="S"))
    s.write(ev.SessionAttached(project_id="P", program_id="Q", session_id="T"))
    v, r = s.material("reported.pdf")
    left, data = s.material("raw.csv")
    upload = s.write(
        ev.FileRegistered(
            project_id="P",
            file_id=new_id(),
            filename="other.csv",
            path="other.csv",
            ref=data,
            classification=Classification.PUBLIC,
        ),
        session="T",
    )
    other = s.write(
        ev.MaterialRegistered(
            project_id="P",
            program_id="Q",
            upload_event_id=upload.id,
            kind="experimental_data",
            source="Another lab",
        )
    ).id
    s.report(v, r, "M")
    run = s.run(data, verified=True)

    def check(raw):
        s.edit(
            ev.MeasuredRecalculationLinked,
            measurement_id="M",
            run_id=run,
            raw_material_version_id=raw,
            value_name="kd",
            tolerance=0,
            tolerance_unit="nM",
        )

    with pytest.raises(ValueError):
        check(other)
    check(left)
    s.write(
        ev.MaterialWithdrawn(
            project_id="P", program_id="Q", version_id=other, reason="Another project arm"
        )
    )
    (m,) = s.view()["measurements"]
    assert m["evidence_grade"] == "recomputable" and not m["needs_review"]
    assert other not in m["dependency_material_ids"]


def test_same_report_requires_independent_readouts_and_preparations(store):
    s = Study(store)
    prep, _ = s.material("preparation-register.csv")
    for bid in ("B1", "B2"):
        s.edit(
            ev.BatchRegistered, candidate_id="A", batch_id=bid, name=bid, material_version_id=prep
        )
    v, r = s.material("both.pdf")
    # Positions refer to the verifier's whitespace-normalized text on page 1.
    s.report(v, r, "a", batch_id="B1", quote="B1 reports 12 nM", quote_start=0, quote_end=16)
    s.report(v, r, "b", batch_id="B2", quote="B2 reports 12 nM", quote_start=26, quote_end=42)
    s.report(v, r, "same", batch_id="B2", quote="reports 12 nM", quote_start=3, quote_end=16)

    def compare(other):
        s.edit(
            ev.MeasuredAgreementChecked,
            measurement_id="a",
            other_measurement_id=other,
            tolerance=0,
            tolerance_unit="nM",
        )

    compare("b")
    assert s.view()["measurements"][0]["evidence_grade"] == "independently_concordant"
    with pytest.raises(ValueError):
        compare("same")


def test_same_table_reimport_different_columns_cannot_make_one_row_independent(store):
    s = Study(store)
    v, r = s.material("combined.csv")

    def issue(mapping, version, rows):
        s.edit(
            ev.MeasuredMappingConfirmed,
            mapping_id=mapping,
            version=version,
            template="Combined",
            columns={"candidate": "Candidate", "value": "KD"},
            defaults={"unit": "nM", "method": "SPR", "property": "Affinity"},
        )
        req = s.write(
            ev.ToolCallRequested(
                call_id=new_id(),
                tool="import_measured_table",
                permission=PermissionClass.WRITE_FS,
                args={"material_version_id": v, "mapping_version_id": mapping},
            )
        )
        packed = [
            dict(
                measurement_id=mid,
                candidate_id="A",
                property_name="Affinity",
                value=12,
                unit="nM",
                method=method,
                conditions="PBS",
                locator=cell,
            )
            for mid, method, cell in rows
        ]
        s.write(
            ev.MeasuredReportImported.model_validate(
                dict(
                    project_id="P",
                    prior_revision=revision(store.db, "P"),
                    import_id=new_id(),
                    source_hash=r.content_hash,
                    material_version_id=v,
                    mode="table",
                    mapping_id=mapping,
                    rows=packed,
                )
            ),
            actor=Actor.TOOL,
            cause=req.id,
        )

    issue("original", 1, [("a", "SPR", "CSV!B2")])
    issue("revised", 2, [("same", "BLI", "CSV!C2"), ("independent", "BLI", "CSV!C3")])

    def compare(peer):
        s.edit(
            ev.MeasuredAgreementChecked,
            measurement_id="a",
            other_measurement_id=peer,
            tolerance=0,
            tolerance_unit="nM",
            orthogonal_reason="Two independently acquired assays",
        )

    with pytest.raises(ValueError):
        compare("same")
    compare("independent")
    assert s.view()["measurements"][0]["evidence_grade"] == "independently_concordant"


def test_duplicate_content_in_one_line_requires_a_unique_original_run_path(store):
    s = Study(store)
    s.write(ev.SessionAttached(project_id="P", program_id="L", session_id="S"))
    pdf, pdf_ref = s.material("summary.pdf")
    left, data = s.material("first.csv")
    other_path = "second.csv"
    upload = s.write(
        ev.FileRegistered(
            project_id="P",
            file_id=new_id(),
            filename=other_path,
            path=other_path,
            ref=data,
            classification=Classification.PUBLIC,
        ),
        session="S",
    )
    right = s.write(
        ev.MaterialRegistered(
            project_id="P",
            program_id="L",
            upload_event_id=upload.id,
            kind="experimental_data",
            source="Different prep",
        )
    ).id
    s.report(pdf, pdf_ref, "point")

    def check(raw, rid):
        s.edit(
            ev.MeasuredRecalculationLinked,
            measurement_id="point",
            run_id=rid,
            raw_material_version_id=raw,
            value_name="kd",
            tolerance=0,
            tolerance_unit="nM",
        )

    with pytest.raises(ValueError):
        check(left, s.run(data))
    exact = s.run(data, paths=[other_path])
    with pytest.raises(ValueError):
        check(left, exact)
    check(right, exact)
    s.write(
        ev.MaterialWithdrawn(
            project_id="P", program_id="L", version_id=left, reason="Earlier preparation"
        )
    )
    m = s.view()["measurements"][0]
    assert m["dependency_material_ids"] == sorted([right, pdf]) and not m["needs_review"]


@pytest.mark.parametrize("legacy", [False, True])
def test_matching_number_without_raw_reduction_is_never_promoted(store, legacy):
    s = Study(store)
    pdf, ref = s.material("report.pdf")
    raw, raw_ref = s.material("data.csv")
    s.report(pdf, ref, "M")
    s.edit(
        ev.MeasuredRecalculationLinked,
        measurement_id="M",
        raw_material_version_id=raw,
        run_id=s.run(raw_ref, paths=["data.csv"], legacy=legacy),
        value_name="kd",
        tolerance=0,
        tolerance_unit="nM",
    )
    (row,) = s.view()["measurements"]
    assert row["recalculations"][0]["matched"]
    assert row["evidence_grade"] == "sourced"
    rebuild(store.db)
    assert s.view()["measurements"] == [row]
