import pytest

from bioquorum.application import settings, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification
from bioquorum.storage.rebuild import rebuild


def test_prior_institutional_reads_pin_the_data_level_across_rebuild(tmp_path):
    c = ResearchControls(workspace.init_project(tmp_path, classification=Classification.INTERNAL))
    project = c.ws.project_id
    internal = Classification.INTERNAL
    assert c.store.authorize_institutional_read(project, internal, internal) == internal
    rebuild(c.store.db)
    with pytest.raises(ValueError, match="institutional"):
        settings.save(
            c, settings.SettingsEdit(revision=None, patch={"project": {"classification": "public"}})
        )
    assert workspace.load(tmp_path).classification == internal
    assert not c.store.read(None, types=["project_settings_changed"])


@pytest.mark.parametrize(
    ("source", "clearance"),
    [
        (Classification.CONFIDENTIAL, Classification.CONFIDENTIAL),
        (Classification.PUBLIC, Classification.PUBLIC),
    ],
)
def test_reader_checks_both_source_and_recipient_before_recording_identifiers(
    tmp_path, source, clearance
):
    c = ResearchControls(workspace.init_project(tmp_path, classification=Classification.INTERNAL))
    with pytest.raises(ValueError, match="classification"):
        c.store.authorize_institutional_read(c.ws.project_id, source, clearance)
    assert not c.store.read(None, types=["institutional_read_authorized"])


def test_stale_reader_cannot_authorize_a_project_after_reclassification(tmp_path):
    c = ResearchControls(workspace.init_project(tmp_path, classification=Classification.INTERNAL))
    c.store.append(
        ev.ProjectSettingsChanged(
            project_id=c.ws.project_id,
            prior_revision=None,
            patch={"project": {"classification": "confidential"}},
        ),
        session_id=None,
        actor=Actor.USER,
    )
    with pytest.raises(ValueError, match="classification"):
        c.store.authorize_institutional_read(
            c.ws.project_id, Classification.INTERNAL, Classification.INTERNAL
        )


@pytest.mark.anyio
async def test_saved_read_revocation_is_effective_for_other_open_controls(tmp_path):
    from bioquorum.application import institutional_sources

    workspace.init_project(tmp_path, classification=Classification.INTERNAL)
    (tmp_path / workspace.CONFIG_FILE).write_text(
        '[institutional_sources.lims]\nkind = "lims"\nmode = "fixture"\n'
        'classification = "internal"\nprojects = ["STUDY-01"]\n'
    )
    editor = ResearchControls(workspace.load(tmp_path))
    reader = ResearchControls(workspace.load(tmp_path))
    assert any(p["target"] == "institution:lims" for p in settings.snapshot(editor)["permissions"])
    settings.save(
        editor,
        settings.SettingsEdit(
            revision=None, patch={"permissions": {"revoked": [["connector", "institution:lims"]]}}
        ),
    )
    for c in (reader, ResearchControls(workspace.load(tmp_path))):
        with pytest.raises(ValueError):
            await institutional_sources.read_snapshot(c, "lims", "STUDY-01", "S-001", "M-001", "r1")
