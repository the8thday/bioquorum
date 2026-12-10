import json
from unittest.mock import Mock

import pytest
import typer
from typer.testing import CliRunner

from bioquorum.application import workspace
from bioquorum.cli.main import app
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, ModelRole
from bioquorum.storage.events import EventStore


@pytest.fixture
def project(tmp_path):
    ws = workspace.init_project(tmp_path, classification=Classification.CONFIDENTIAL)
    (tmp_path / "bioquorum.toml").write_text(
        '[providers.lab]\nkind = "openai-compatible"\nbase_url = "https://lab.example/v1"\n'
        'allowed_classifications = ["confidential"]\n[roles]\nworker = "lab:worker"\n'
    )
    return ws


def test_cli_consent_needs_a_terminal_and_an_affirmative_answer(project, monkeypatch):
    command = ["models", "consent", "lab", "-C", str(project.root)]
    runner = CliRunner()
    store = EventStore(project.database())
    piped = runner.invoke(app, command, input="y\n")
    assert piped.exit_code != 0 and "terminal" in piped.output
    monkeypatch.setattr(typer, "get_text_stream", lambda name: Mock(isatty=lambda: True))
    refused = runner.invoke(app, command, input="\n")
    for detail in ("confidential", "lab.example", "conversation", "tool results", "retention"):
        assert detail in refused.output
    assert not store.read(None, types=["model_disclosure_consented"])


def test_cli_consent_changes_routes_and_audit_survives_revocation(project, monkeypatch):
    runner = CliRunner()
    args = ["models", "-C", str(project.root)]
    monkeypatch.setattr(typer, "get_text_stream", lambda name: Mock(isatty=lambda: True))
    assert "none allowed" in runner.invoke(app, args).output
    granted = runner.invoke(app, [*args, "consent", "lab"], input="y\n")
    assert granted.exit_code == 0, granted.output
    assert "lab:worker" in runner.invoke(app, args).output
    store = EventStore(project.database())
    (grant,) = store.read(None, types=["model_disclosure_consented"])
    assert grant.id in granted.output
    assert runner.invoke(app, [*args, "consent", "lab"]).exit_code == 0
    assert len(store.read(None, types=["model_disclosure_consented"])) == 1
    sid = workspace.start_session(project, store, "Test disclosure records")
    store.append(
        ev.ModelCallStarted(
            call_id="call-1",
            provider="lab",
            model="worker",
            role=ModelRole.WORKER,
            classification=Classification.CONFIDENTIAL,
            disclosure_consent_id=grant.id,
        ),
        session_id=sid,
        actor=Actor.AGENT,
    )
    revoked = runner.invoke(app, [*args, "revoke", "lab"])
    assert revoked.exit_code == 0, revoked.output
    assert "none allowed" in runner.invoke(app, args).output
    audit = runner.invoke(app, [*args, "disclosures", grant.id])
    assert audit.exit_code == 0, audit.output
    (row,) = json.loads(audit.output)
    assert row["call_id"] == "call-1" and row["session_id"] == sid and row["role"] == "worker"
    assert runner.invoke(app, [*args, "disclosures", "missing"]).exit_code == 1


def test_model_consent_refuses_a_config_ceiling_and_respects_the_project_lock(project):
    runner = CliRunner()
    args = ["models", "consent", "lab", "-C", str(project.root)]
    with workspace.project_lock(project.root):
        assert "owns this project" in runner.invoke(app, args).output
    cfg = project.root / "bioquorum.toml"
    cfg.write_text(cfg.read_text().replace('["confidential"]', '["internal"]'))
    result = runner.invoke(app, args, input="y\n")
    assert result.exit_code == 1 and "allowed_classifications" in result.output


def test_cli_opening_a_changed_endpoint_expires_the_original_grant(project, monkeypatch):
    runner = CliRunner()
    args = ["models", "-C", str(project.root)]
    monkeypatch.setattr(typer, "get_text_stream", lambda name: Mock(isatty=lambda: True))
    assert runner.invoke(app, [*args, "consent", "lab"], input="y\n").exit_code == 0
    cfg = project.root / "bioquorum.toml"
    original = cfg.read_text()
    cfg.write_text(original.replace("lab.example", "new.example"))
    assert "none allowed" in runner.invoke(app, args).output
    cfg.write_text(original)
    assert "none allowed" in runner.invoke(app, args).output
    with workspace.project_lock(project.root):
        listing = runner.invoke(app, args)
        assert listing.exit_code == 0 and "none allowed" in listing.output
