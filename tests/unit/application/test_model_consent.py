import pytest

from bioquorum.application import model_consent, workspace
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification
from bioquorum.storage.events import EventStore


@pytest.fixture
def target(tmp_path):
    ws = workspace.init_project(tmp_path, classification=Classification.CONFIDENTIAL)
    ws.config["providers"] = {
        "lab": {
            "kind": "openai-compatible",
            "base_url": "https://models.example.org/v1",
            "allowed_classifications": ["confidential"],
        }
    }
    return ws, EventStore(ws.database())


def change(target, snapshot, grant):
    ws, store = target
    return model_consent.set_disclosure(
        ws,
        store,
        "lab",
        grant=grant,
        endpoint_host=snapshot["endpoint_host"],
        classification=Classification(snapshot["classification"]),
        prior_revision=snapshot["revision"],
    )


def test_researcher_only_confirms_the_reviewed_destination_and_classification(target):
    ws, store = target
    status = model_consent.disclosure_status(ws, store, "lab")
    assert status["requires_consent"] and status["permitted_by_config"] and not status["granted"]
    assert (
        status["classification"] == "confidential"
        and status["endpoint_host"] == "models.example.org"
    )
    accepted = change(target, status, True)
    assert accepted["grant_id"] == accepted["revision"] and accepted["granted"]
    assert change(target, accepted, False)["granted"] is False
    with pytest.raises(ValueError, match="changed"):
        change(target, status, True)
    latest = model_consent.disclosure_status(ws, store, "lab")
    ws.config["providers"]["lab"]["base_url"] = "https://alternate.example.org/v1"
    with pytest.raises(ValueError, match="changed"):
        change(target, latest, True)


@pytest.mark.parametrize(
    "settings",
    [{"base_url": "http://127.0.0.1:8000/v1"}, {"allowed_classifications": ["public"]}],
)
def test_neither_local_endpoints_nor_disallowed_levels_accept_a_grant(target, settings):
    ws, store = target
    ws.config["providers"]["lab"].update(settings)
    state = model_consent.disclosure_status(ws, store, "lab")
    with pytest.raises(ValueError):
        change(target, state, True)
    assert not store.read(None, types=["model_disclosure_consented"])


def test_old_destination_can_be_revoked_after_host_and_config_change(target):
    ws, store = target
    original = model_consent.disclosure_status(ws, store, "lab")
    change(target, original, True)
    ws.config["providers"]["lab"].update(
        base_url="https://replacement.example.org/v1", allowed_classifications=["public"]
    )
    current = model_consent.disclosure_status(ws, store, "lab")
    assert not current["granted"] and current["can_revoke"]
    assert current["granted_host"] == original["endpoint_host"]
    assert not change(target, current, False)["can_revoke"]
    [revoke] = store.read(None, types=["model_disclosure_revoked"])
    assert revoke.payload["endpoint_host"] == original["endpoint_host"]


def test_removed_provider_remains_revocable_and_cannot_regain_consent(target):
    ws, store = target
    change(target, model_consent.disclosure_status(ws, store, "lab"), True)
    old_config = ws.config["providers"].pop("lab")
    assert model_consent.disclosure_providers(ws, store) == ["lab"]
    retired = model_consent.disclosure_status(ws, store, "lab")
    assert retired["can_revoke"] and not retired["configured"] and not retired["granted"]
    with pytest.raises(ValueError):
        change(target, retired, True)
    assert not change(target, retired, False)["can_revoke"]
    assert model_consent.disclosure_providers(ws, store) == []
    ws.config["providers"]["lab"] = old_config
    assert not model_consent.disclosure_status(ws, store, "lab")["granted"]


def test_another_process_changing_a_saved_host_invalidates_a_stale_confirmation(target):
    ws, store = target
    shown = model_consent.disclosure_status(ws, store, "lab")
    store.append(
        ev.ProjectSettingsChanged(
            project_id=ws.project_id,
            prior_revision=None,
            patch={"providers": {"lab": {"base_url": "https://new.example.org/v1"}}},
        ),
        session_id=None,
        actor=Actor.USER,
    )
    with pytest.raises(ValueError, match="changed"):
        change(target, shown, True)
    fresh = model_consent.disclosure_status(ws, store, "lab")
    assert fresh["endpoint_host"] == "new.example.org" and change(target, fresh, True)["granted"]


@pytest.mark.anyio
@pytest.mark.parametrize("entry", ["sdk", "workbench"])
async def test_opening_the_project_records_external_host_change_once(tmp_path, entry):
    from bioquorum.application.controls import ResearchControls
    from bioquorum.sdk import open_project
    from bioquorum.server.app import create_app
    from bioquorum.storage.rebuild import rebuild

    workspace.init_project(tmp_path, classification=Classification.CONFIDENTIAL)
    path = tmp_path / workspace.CONFIG_FILE
    original = '[providers.lab]\nkind="openai-compatible"\nbase_url="https://a.example/v1"\nallowed_classifications=["confidential"]\n'
    path.write_text(original)
    ws = workspace.load(tmp_path)
    store = EventStore(ws.database())
    accepted = change((ws, store), model_consent.disclosure_status(ws, store, "lab"), True)
    path.write_text(original.replace("a.example", "b.example"))
    for _ in range(2):
        if entry == "sdk":
            async with open_project(tmp_path):
                pass
        else:
            app = create_app(ResearchControls(workspace.load(tmp_path)), "127.0.0.1:7222")
            async with app.router.lifespan_context(app):
                pass
    path.write_text(original)
    [observed] = store.read(None, types=["model_disclosure_invalidated"])
    assert observed.actor == Actor.SYSTEM and observed.payload["grant_id"] == accepted["grant_id"]
    assert (
        observed.payload["endpoint_host"] == "a.example"
        and observed.payload["observed_host"] == "b.example"
    )
    rebuild(store.db)
    after = model_consent.disclosure_status(workspace.load(tmp_path), store, "lab")
    assert (
        not after["granted"]
        and not after["can_revoke"]
        and not store.read(None, types=["model_disclosure_revoked"])
    )
    assert change((ws, store), after, True)["granted"]
