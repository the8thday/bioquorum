import pytest

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, ModelRole
from bioquorum.storage.disclosure_audit import calls_for_consent
from bioquorum.storage.rebuild import rebuild, snapshot

LEVEL = Classification.CONFIDENTIAL
HOST = "models.example.org"


@pytest.fixture
def project(store):
    store.append(
        ev.ProjectCreated(project_id="p", name="Test", root_dir=".", classification=LEVEL),
        session_id=None,
        actor=Actor.USER,
    )
    return "p"


def decision(project, *, grant=True, prior_revision=None, host=HOST):
    payload = ev.ModelDisclosureConsented if grant else ev.ModelDisclosureRevoked
    return payload(
        project_id=project,
        provider="lab",
        endpoint_host=host,
        classification=LEVEL,
        prior_revision=prior_revision,
    )


def test_disclosure_audit_keeps_each_grants_calls_separate(store, project):
    def record_call(session: str, grant_id: str) -> None:
        store.append(
            ev.SessionCreated(project_id=project, title=session),
            actor=Actor.USER,
            session_id=session,
        )
        store.append(
            ev.ModelCallStarted(
                call_id=session + "-call",
                model="m",
                provider="lab",
                role=ModelRole.WORKER,
                classification=LEVEL,
                disclosure_consent_id=grant_id,
            ),
            actor=Actor.AGENT,
            session_id=session,
        )

    first = store.append(decision(project), actor=Actor.USER, session_id=None)
    record_call("s1", first.id)
    revoked = store.append(
        decision(project, grant=False, prior_revision=first.id), actor=Actor.USER, session_id=None
    )
    second = store.append(
        decision(project, prior_revision=revoked.id), actor=Actor.USER, session_id=None
    )
    record_call("s2", second.id)
    assert [r["call_id"] for r in calls_for_consent(store, project, first.id)] == ["s1-call"]
    assert [r["call_id"] for r in calls_for_consent(store, project, second.id)] == ["s2-call"]
    with pytest.raises(LookupError):
        calls_for_consent(store, "another-project", first.id)
    with pytest.raises(LookupError):
        calls_for_consent(store, project, revoked.id)


def test_grants_are_scoped_to_project_provider_host_and_survive_rebuild(store, project):
    event = store.append(decision(project), session_id=None, actor=Actor.USER)
    assert event.parsed() == decision(project) and event.ts and event.actor == Actor.USER
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) == event.id
    assert store.model_disclosure_grant(project, "lab", "other.example.org", LEVEL) is None
    assert store.model_disclosure_grant(project, "alt", HOST, LEVEL) is None
    assert store.model_disclosure_grant("other", "lab", HOST, LEVEL) is None
    revoked = store.append(
        decision(project, grant=False, prior_revision=event.id), session_id=None, actor=Actor.USER
    )
    assert revoked.parsed().event_type == "model_disclosure_revoked"
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) is None
    before = snapshot(store.db)
    rebuild(store.db)
    assert snapshot(store.db) == before
    with pytest.raises(ValueError, match="changed"):
        store.append(decision(project, prior_revision=event.id), session_id=None, actor=Actor.USER)
    new = store.append(
        decision(project, prior_revision=revoked.id), session_id=None, actor=Actor.USER
    )
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) == new.id


@pytest.mark.parametrize(
    ("actor", "sid"), [(Actor.AGENT, None), (Actor.SYSTEM, None), (Actor.USER, "session")]
)
def test_only_project_level_user_can_change_disclosure(store, project, actor, sid):
    count = store.count()
    with pytest.raises(ValueError, match="researcher"):
        store.append(decision(project), session_id=sid, actor=actor)
    assert store.count() == count


def test_reclassification_cannot_restore_an_old_consent(store, project):
    store.append(decision(project), session_id=None, actor=Actor.USER)
    low = store.append(
        ev.ProjectSettingsChanged(
            project_id=project,
            prior_revision=None,
            patch={"project": {"classification": "internal"}},
        ),
        session_id=None,
        actor=Actor.USER,
    )
    with pytest.raises(ValueError, match="classification"):
        store.append(decision(project), session_id=None, actor=Actor.USER)
    store.append(
        ev.ProjectSettingsChanged(
            project_id=project,
            prior_revision=low.id,
            patch={"project": {"classification": "confidential"}},
        ),
        session_id=None,
        actor=Actor.USER,
    )
    rebuild(store.db)
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) is None


def test_recorded_host_changes_invalidate_a_grant_even_after_switching_back(store, project):
    grant = store.append(decision(project), session_id=None, actor=Actor.USER)
    revision = None
    for host in (HOST, "alternate.example.org", HOST):
        revision = store.append(
            ev.ProjectSettingsChanged(
                project_id=project,
                prior_revision=revision,
                patch={"providers": {"lab": {"base_url": f"https://{host}/another-path"}}},
            ),
            session_id=None,
            actor=Actor.USER,
        ).id
        if len(store.read(None, types=["project_settings_changed"])) == 1:
            assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) == grant.id
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) is None
    rebuild(store.db)
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) is None


def test_old_observation_cannot_invalidate_a_new_grant(store, project):
    first = store.append(decision(project), session_id=None, actor=Actor.USER)
    second = store.append(
        decision(project, prior_revision=first.id), session_id=None, actor=Actor.USER
    )
    stale = ev.ModelDisclosureInvalidated(
        project_id=project,
        provider="lab",
        grant_id=first.id,
        endpoint_host=HOST,
        observed_host="new.example",
    )
    with pytest.raises(ValueError, match="changed"):
        store.append(stale, session_id=None, actor=Actor.SYSTEM)
    for actor in (Actor.AGENT, Actor.USER):
        with pytest.raises(ValueError, match="system"):
            store.append(
                stale.model_copy(update={"grant_id": second.id}), session_id=None, actor=actor
            )
    assert store.model_disclosure_grant(project, "lab", HOST, LEVEL) == second.id
