from datetime import UTC, datetime

import pytest

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification
from bioquorum.core.hashing import sha256_bytes
from bioquorum.core.institution import SourceMetadata
from bioquorum.core.refs import DataRef
from bioquorum.storage import materials
from bioquorum.storage.rebuild import rebuild, snapshot


def revision(number, *, prior=None, status="active", mode="snapshot", record="sample-measure"):
    available = mode == "snapshot" and status != "withdrawn"
    data = SourceMetadata.model_validate(
        dict(
            source_id="in_lab",
            source_instance="fixture-v1",
            source_kind="lims",
            source_project_id="study",
            record_id=record,
            sample_id="s1",
            sample_name="duplicate",
            classification=Classification.INTERNAL,
            revision=f"r{number}",
            revision_seq=number,
            collected_at=datetime(2026, 11, 1, tzinfo=UTC),
            unit="mg",
            status=status,
            retention=mode if available else "reference",
            export_allowed=available,
            verification="Ask the study custodian.",
            filename="input.csv" if available else None,
        )
    )
    return ev.InstitutionalRevisionImported(
        project_id="P",
        program_id="line",
        classification=data.classification,
        metadata=data,
        prior_version_id=prior,
        ref=DataRef(uri="cas://sample", content_hash=sha256_bytes(str(number).encode()), size=1)
        if available
        else None,
        input_path=f"institution-{number}.csv" if available else None,
    )


def add(store, p):
    return store.append(p, session_id=None, actor=Actor.USER)


@pytest.fixture
def program(store):
    add(
        store,
        ev.ProjectCreated(
            project_id="P", name="project", root_dir=".", classification=Classification.INTERNAL
        ),
    )
    add(store, ev.ProgramCreated(project_id="P", program_id="line", name="Program"))
    return store


def test_corrections_reference_only_and_tombstone_rebuild(program):
    store = program
    a = add(store, revision(1))
    b = add(store, revision(2, prior=a.id, mode="reference"))
    c = add(store, revision(3, prior=b.id, status="withdrawn"))
    rows = materials.list_versions(store.db, "P", "line")
    assert [r["material_id"] for r in rows] == [a.id] * 3
    assert [r["id"] for r in rows] == [a.id, b.id, c.id]
    assert [r["content_available"] for r in rows] == [True, False, False]
    assert [r["hash"] is None for r in rows] == [False, True, True]
    assert rows[-1]["status"] == "withdrawn" and rows[-1]["institution"]["revision_seq"] == 3
    before = snapshot(store.db)
    rebuild(store.db)
    assert snapshot(store.db) == before


def test_reject_stale_conflicting_studies_and_manual_withdrawal(program):
    store = program
    a = add(store, revision(2))
    for invalid in [
        revision(1, prior=a.id),
        revision(3),
        revision(2, prior=a.id),
        ev.MaterialWithdrawn(project_id="P", program_id="line", version_id=a.id, reason="Manual"),
    ]:
        with pytest.raises(ValueError):
            add(store, invalid)
    assert len(materials.list_versions(store.db, "P", "line")) == 1


def test_gateway_switch_and_post_rebuild_project_downgrade_are_rejected(program):
    original = add(program, revision(1))
    later = revision(2, prior=original.id)
    for update in ({"source_instance": "gateway-A"}, {"source_kind": "database"}):
        with pytest.raises(ValueError, match="gateway or source type"):
            add(
                program,
                later.model_copy(update={"metadata": later.metadata.model_copy(update=update)}),
            )
    rebuild(program.db)
    with pytest.raises(ValueError, match="below the recorded"):
        add(
            program,
            ev.ProjectSettingsChanged(
                project_id="P", prior_revision=None, patch={"project": {"classification": "public"}}
            ),
        )


@pytest.mark.parametrize("metadata_only", [True, False])
def test_insufficient_project_clearance_is_rejected_even_on_first_import(program, metadata_only):
    p = revision(1, mode="reference" if metadata_only else "snapshot")
    high = Classification.CONFIDENTIAL
    with pytest.raises(ValueError, match="clearance"):
        add(
            program,
            p.model_copy(
                update={
                    "classification": high,
                    "metadata": p.metadata.model_copy(update={"classification": high}),
                }
            ),
        )
    assert materials.list_versions(program.db, "P", "line") == []
