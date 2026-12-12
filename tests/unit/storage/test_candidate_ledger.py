from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from zipfile import ZipFile

import pytest

from bioquorum.application import workspace
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.ids import new_id
from bioquorum.core.refs import NamedValue
from bioquorum.storage.candidates import ledger, revision, source_options
from bioquorum.storage.events import EventStore
from bioquorum.storage.rebuild import rebuild, snapshot

OLD = Path(__file__).resolve().parents[3] / "examples/v1/projects/correction.zip"


@pytest.fixture
def old_workspace(tmp_path):
    with ZipFile(OLD) as archive:
        archive.extractall(tmp_path)
    return workspace.load(tmp_path)


def test_old_project_opens_with_empty_candidates_and_keeps_its_research(old_workspace):

    ws = old_workspace
    db = ws.database()
    before = snapshot(db)
    assert before["programs"] and before["sessions"] and len(before["material_versions"]) == 2
    original_events = list(EventStore(db).iter_all())
    first = ledger(db, ws.project_id)
    assert first["revision"] is revision(db, ws.project_id) is None and first["candidates"] == []
    record = EventStore(db).append(
        ev.CandidateRegistered(
            project_id=ws.project_id,
            prior_revision=None,
            candidate_id=new_id(),
            name="C7",
            source="Research notebook",
        ),
        session_id=None,
        actor=Actor.USER,
    )
    assert ledger(db, ws.project_id)["revision"] == revision(db, ws.project_id) == record.id
    rebuild(db)
    after = snapshot(db)
    assert all(before[k] == after[k] for k in ("programs", "sessions", "material_versions"))
    assert list(EventStore(db).iter_all()) == [*original_events, record]


def test_identity_alias_lineage_reversible_merge_and_immutable_measurements(old_workspace):

    ws = old_workspace
    db = ws.database()
    store = EventStore(db)
    material = snapshot(db)["material_versions"][-1]["id"]
    pid = ws.project_id

    def issue(cls, **kw):
        rev = ledger(db, pid)["revision"]
        return store.append(
            cls(project_id=pid, prior_revision=rev, **kw), session_id=None, actor=Actor.USER
        )

    a, b, first, second, batch, m1, m2 = (new_id() for _ in range(7))
    issue(ev.CandidateRegistered, candidate_id=a, name="C7", source="Notebook")
    issue(ev.CandidateRegistered, candidate_id=b, name="C7", source="CRO")
    before = ledger(db, pid)
    assert before["alias_conflicts"][0]["candidate_ids"] == [a, b]
    assert before["candidates"][0]["sequence_status"] == "unsequenced"
    construct = dict(
        candidate_id=a,
        format="Fab",
        chains={"H": "ACD", "L": "TV"},
        variable_regions={"VH": "AC", "VL": "TV"},
    )
    issue(ev.ConstructRegistered, construct_id=first, **construct)
    issue(ev.ConstructRegistered, construct_id=second, **{**construct, "format": "IgG"})
    with pytest.raises(ValueError):
        issue(
            ev.ConstructRegistered,
            construct_id=new_id(),
            **{
                **construct,
                "chains": {"H": "ATD", "L": "TV"},
                "variable_regions": {"VH": "AT", "VL": "TV"},
            },
        )
    issue(ev.ConstructRegistered, construct_id=new_id(), **{**construct, "candidate_id": b})
    assert ledger(db, pid)["sequence_conflicts"]
    issue(
        ev.BatchRegistered,
        candidate_id=a,
        construct_id=first,
        batch_id=batch,
        name="Lot 1",
        supplier="CRO",
        host="CHO",
        prepared_on="2026-01-01",
        material_version_id=material,
    )
    measure = dict(
        candidate_id=a,
        property_name="binding",
        value=0.5,
        unit="nM",
        method="SPR",
        conditions="25 C",
        material_version_id=material,
        locator="Table 1, row 2",
    )
    issue(ev.CandidateMeasurementRecorded, measurement_id=m1, **measure)
    issue(ev.CandidateMeasurementRecorded, measurement_id=m2, **measure)
    issue(
        ev.CandidateMeasurementAttributed,
        candidate_id=a,
        measurement_id=m1,
        batch_id=batch,
        construct_id=first,
        reason="CRO identified the lot",
    )
    with pytest.raises(ValueError):
        issue(
            ev.CandidateMeasurementAttributed,
            candidate_id=b,
            measurement_id=m1,
            construct_id=first,
            batch_id=batch,
            reason="unrelated",
        )
    issue(ev.CandidateStatusChanged, candidate_id=a, status="paused", reason="Await repeat")
    issue(ev.CandidatesMerged, candidate_id=a, target_id=b, reason="CRO confirmed identity")
    merged = ledger(db, pid)
    assert merged["alias_conflicts"] == [] and merged["sequence_conflicts"] == []
    assert [row["resolved_id"] for row in merged["measurements"]] == [b, b]
    issue(ev.CandidateSplit, candidate_id=a, reason="CRO corrected the labels")
    split = ledger(db, pid)
    assert len(split["alias_conflicts"]) == 1 and split["sequence_conflicts"]
    assert [row["batch_id"] for row in split["measurements"]] == [batch, None]
    assert len(split["history"]) == 12
    rebuild(db)
    assert ledger(db, pid) == split


def test_changes_reject_stale_or_model_authored_writes_and_source_mismatch(old_workspace):

    ws = old_workspace
    store = EventStore(ws.database())
    cid = new_id()
    base = dict(project_id=ws.project_id, candidate_id=cid, name="C1", source="Owner")
    new = ev.CandidateRegistered.model_validate({**base, "prior_revision": None})
    for actor in (Actor.AGENT, Actor.TOOL):
        with pytest.raises(ValueError):
            store.append(new, session_id=None, actor=actor)
    first = store.append(new, session_id=None, actor=Actor.USER)
    with pytest.raises(ValueError):
        store.append(new, session_id=None, actor=Actor.USER)
    measure = dict(
        project_id=ws.project_id,
        prior_revision=first.id,
        candidate_id=cid,
        property_name="signal",
        value=2,
        unit="AU",
        method="SPR",
        conditions="25 C",
        locator="control_mean",
    )
    for source in (dict(material_version_id="missing"), dict(run_id="missing")):
        with pytest.raises(ValueError):
            store.append(
                ev.CandidateMeasurementRecorded.model_validate(
                    {**measure, **source, "measurement_id": new_id()}
                ),
                session_id=None,
                actor=Actor.USER,
            )
    assert ledger(store.db, ws.project_id)["measurements"] == []


def test_construct_material_and_derivation_are_validated_atomically(old_workspace):

    ws = old_workspace
    store = EventStore(ws.database())
    pid = ws.project_id
    material = snapshot(store.db)["material_versions"][-1]["id"]
    parent = store.append(
        ev.CandidateRegistered(
            project_id=pid, candidate_id="P", name="Parent", source="Notebook", prior_revision=None
        ),
        session_id=None,
        actor=Actor.USER,
    )
    child = ev.CandidateRegistered(
        project_id=pid,
        prior_revision=parent.id,
        candidate_id="C",
        name="Child",
        source="Notebook",
        parent_ids=["P"],
    )
    construct = dict(
        project_id=pid,
        prior_revision=parent.id,
        candidate_id="C",
        construct_id="A",
        format="Fab",
        chains={"H": "ACDE"},
        variable_regions={"VH": "ACD"},
        material_version_id=material,
    )
    # Nothing was sequenced for the purported parent. No known change can distinguish the child.
    before = store.count()
    with pytest.raises(ValueError, match="reason"):
        store.append_chain(
            [child, ev.ConstructRegistered.model_validate(construct)],
            actor=Actor.USER,
            session_id=None,
        )
    assert store.count() == before and len(ledger(store.db, pid)["candidates"]) == 1
    reasoned = {**construct, "override_reason": "Separate deposit, identity confirmed by the owner"}
    with pytest.raises(ValueError, match="material"):
        store.append_chain(
            [
                child,
                ev.ConstructRegistered.model_validate(
                    {**reasoned, "material_version_id": "missing"}
                ),
            ],
            actor=Actor.USER,
            session_id=None,
        )
    events = store.append_chain(
        [child, ev.ConstructRegistered.model_validate(reasoned)], actor=Actor.USER, session_id=None
    )
    assert events[1].causation_id == events[0].id == events[1].payload["prior_revision"]
    record = ledger(store.db, pid)["constructs"][0]
    assert record["material_version_id"] == material and record["source_hash"]
    rebuild(store.db)
    assert ledger(store.db, pid)["constructs"][0] == record


def test_competing_writes_cannot_take_the_same_revision(tmp_path):

    ws = workspace.init_project(tmp_path)
    store = EventStore(ws.database())
    barrier = Barrier(2)

    def register(cid):
        command = ev.CandidateRegistered(
            project_id=ws.project_id,
            prior_revision=None,
            candidate_id=cid,
            name=cid,
            source="Notebook",
        )
        barrier.wait(timeout=5)
        try:
            store.append(command, actor=Actor.USER, session_id=None)
        except ValueError as exc:
            assert "revision" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(register, ["A", "B"])) == [False, True]
    assert len(ledger(store.db, ws.project_id)["candidates"]) == 1


def test_evidence_requires_exact_named_run_values_owned_by_the_project(store):

    def append(payload, actor=Actor.USER, session=None):
        return store.append(payload, actor=actor, session_id=session)

    for project in ("P", "Q"):
        append(ev.ProjectCreated(project_id=project, name="Study", root_dir="."))
        append(ev.SessionCreated(project_id=project, title="Coordinates"), session=project)
        append(
            ev.RunStarted(run_id=project, kernel_id="k", code="pass", code_hash="h"),
            session=project,
        )
        append(
            ev.RunFinished(
                run_id=project, run_key="r", values=[NamedValue(name="sites", value=14)]
            ),
            session=project,
            actor=Actor.TOOL,
        )
    head = append(
        ev.CandidateRegistered(
            project_id="P", prior_revision=None, candidate_id="A", name="A", source="Intake"
        )
    )
    fields = dict(
        project_id="P",
        prior_revision=head.id,
        candidate_id="A",
        measurement_id="M",
        run_id="P",
        locator="sites",
        value=14,
        unit="unknown",
        kind="computed",
        method="Count",
        property_name="sites",
    )
    for bad in (
        {"run_id": "Q"},
        {"value": 3},
        {"locator": "missing"},
        {"unit": "nM"},
        {"unit": "1"},
    ):
        with pytest.raises(ValueError, match="successful run"):
            append(ev.CandidateMeasurementRecorded.model_validate({**fields, **bad}))
    append(ev.CandidateMeasurementRecorded.model_validate(fields))
    view = ledger(store.db, "P")
    point = view["measurements"][0]
    assert point["source_event_id"] and point["normalized_value"] == "14"
    assert [r["id"] for r in source_options(store.db, "P")["runs"]] == ["P"]
    assert not ledger(store.db, "Q")["measurements"]
    rebuild(store.db)
    assert ledger(store.db, "P") == view


def test_proposal_keeps_original_identity_across_merge_confirmation_and_split(old_workspace):

    ws = old_workspace
    store = EventStore(ws.database())
    pid = ws.project_id

    def owner(payload):
        return store.append(payload, session_id=None, actor=Actor.USER)

    first = owner(
        ev.CandidateRegistered(
            project_id=pid, prior_revision=None, candidate_id="A", name="A", source="Lab"
        )
    )
    second = owner(
        ev.CandidateRegistered(
            project_id=pid, prior_revision=first.id, candidate_id="B", name="B", source="CRO"
        )
    )
    rows = snapshot(store.db)
    material = rows["material_versions"][-1]
    session = next(
        r["id"] for r in rows["program_sessions"] if r["program_id"] == material["program_id"]
    )
    proposed = dict(
        project_id=pid,
        prior_revision=second.id,
        candidate_id="A",
        value=3,
        unit="nM",
        locator="B2",
        material_version_id=material["id"],
        method="BLI",
        property_name="KD",
    )
    payload = ev.CandidateMeasurementProposed.model_validate(
        {**proposed, "proposal_id": "proposal"}
    )
    before = store.count()
    with pytest.raises(ValueError):
        store.append(payload, session_id=None, actor=Actor.TOOL)
    assert store.count() == before
    request = store.append(
        ev.ToolCallRequested(
            call_id=new_id(),
            tool="propose_candidate_measurement",
            permission=PermissionClass.WRITE_FS,
        ),
        actor=Actor.AGENT,
        session_id=session,
    )
    with pytest.raises(ValueError, match="researcher"):
        store.append(
            ev.CandidateStatusChanged(
                project_id=pid,
                prior_revision=second.id,
                candidate_id="A",
                status="advanced",
                reason="Model request",
            ),
            session_id=None,
            actor=Actor.USER,
            causation_id=request.id,
        )
    issued = store.append(payload, session_id=None, actor=Actor.TOOL, causation_id=request.id)
    with pytest.raises(ValueError):
        owner(
            ev.CandidateMeasurementRecorded.model_validate(
                {
                    **proposed,
                    "candidate_id": "B",
                    "prior_revision": issued.id,
                    "proposal_id": "proposal",
                    "measurement_id": "M",
                }
            )
        )
    merged = owner(
        ev.CandidatesMerged(
            project_id=pid,
            prior_revision=issued.id,
            candidate_id="A",
            target_id="B",
            reason="Duplicate",
        )
    )
    confirmed = owner(
        ev.CandidateMeasurementRecorded.model_validate(
            {
                **proposed,
                "candidate_id": "B",
                "prior_revision": merged.id,
                "proposal_id": "proposal",
                "measurement_id": "M",
            }
        )
    )
    assert ledger(store.db, pid)["measurements"][0]["resolved_id"] == "B"
    owner(
        ev.CandidateSplit(
            project_id=pid, prior_revision=confirmed.id, candidate_id="A", reason="Different donors"
        )
    )
    after = ledger(store.db, pid)
    assert after["measurements"][0]["resolved_id"] == after["proposals"][0]["candidate_id"] == "A"
    rebuild(store.db)
    assert ledger(store.db, pid) == after


def test_protected_materials_cannot_back_candidate_data(store):
    from bioquorum.core.enums import Classification
    from tests.unit.storage.test_institutional_materials import revision as institutional_revision

    def owner(payload):
        return store.append(payload, actor=Actor.USER, session_id=None)

    for project in ("P", "Q"):
        owner(
            ev.ProjectCreated(
                project_id=project,
                name=project,
                root_dir=".",
                classification=Classification.INTERNAL,
            )
        )
        owner(ev.ProgramCreated(project_id=project, program_id=project + "-line", name="Intake"))
    version = owner(institutional_revision(1).model_copy(update={"program_id": "P-line"}))
    withdrawn = owner(
        institutional_revision(2, status="withdrawn", prior=version.id).model_copy(
            update={"program_id": "P-line"}
        )
    )
    restricted = owner(
        institutional_revision(1, mode="reference", record="internal").model_copy(
            update={"program_id": "P-line"}
        )
    )
    foreign = owner(
        institutional_revision(1).model_copy(update={"project_id": "Q", "program_id": "Q-line"})
    )
    head = owner(
        ev.CandidateRegistered(
            project_id="P", prior_revision=None, candidate_id="A", name="A", source="LIMS"
        )
    )
    options = source_options(store.db, "P")["materials"]
    assert all(not row["content_available"] for row in options)
    for invalid_id in (version.id, withdrawn.id, restricted.id, foreign.id):
        with pytest.raises(ValueError, match="retained material"):
            owner(
                ev.BatchRegistered(
                    project_id="P",
                    prior_revision=head.id,
                    candidate_id="A",
                    batch_id="B",
                    name="Lot",
                    material_version_id=invalid_id,
                )
            )
    assert not ledger(store.db, "P")["batches"]


def test_run_source_uses_the_tool_result_at_that_point_in_replay(store):
    def append(payload, session=None, actor=Actor.USER):
        return store.append(payload, session_id=session, actor=actor)

    append(ev.ProjectCreated(project_id="P", name="P", root_dir="."))
    append(ev.SessionCreated(project_id="P", title="Assay"), "S")
    append(ev.RunStarted(run_id="R", kernel_id="K", code="", code_hash="h"), "S")
    result = ev.RunFinished(
        run_id="R", run_key="k", values=[NamedValue(name="count", value=5, unit="1")]
    )
    first = append(result, "S", Actor.TOOL)
    head = append(
        ev.CandidateRegistered(
            project_id="P", prior_revision=None, candidate_id="A", name="A", source="Label"
        )
    )
    append(
        ev.CandidateMeasurementRecorded(
            project_id="P",
            prior_revision=head.id,
            candidate_id="A",
            measurement_id="M",
            run_id="R",
            locator="count",
            value=5,
            unit="1",
            method="Count",
            property_name="count",
        )
    )
    append(
        ev.RunFinished(
            run_id="R", run_key="different", values=[NamedValue(name="count", value=2, unit="1")]
        ),
        "S",
        Actor.TOOL,
    )
    assert source_options(store.db, "P")["runs"][0]["values"][0]["value"] == 2
    rebuild(store.db)
    assert ledger(store.db, "P")["measurements"][0]["source_event_id"] == first.id
