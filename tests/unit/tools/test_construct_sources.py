"""An owner-only check must never pair unrelated records or expose arbitrary FASTA metadata."""

from dataclasses import replace
from typing import Any

import pytest

from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.core.enums import Actor, PermissionClass, PermissionScope
from bioquorum.core.ids import new_id
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolContext, default_registry, invoke
from bioquorum.tools.construct_checks import CHECK_CONSTRUCT, _fasta_record


@pytest.mark.parametrize(
    "fasta",
    [
        ">H\nAAAA\n>H duplicate\nAAAA",
        ">A\nAAAA\n>B\nAAAA",
        ">A\nAAAT",
        ">H\nAA-X",
        ">H\nAAß",
        ">H\n",
        "no FASTA header",
    ],
)
def test_unresolvable_or_malformed_source_fails_closed(tmp_path, fasta):
    path = tmp_path / "original.fasta"
    path.write_text(fasta)
    with pytest.raises(ValueError):
        _fasta_record(path, "version", {"H": "AAAA"})


def test_source_record_limit_does_not_allow_a_partial_match(tmp_path):
    path = tmp_path / "large.faa"
    path.write_text(">H\nAAAA\n" + ">unrelated\nCCCC\n" * 4096)
    with pytest.raises(ValueError, match="Too many"):
        _fasta_record(path, "version", {"H": "AAAA"})


def test_source_selection_is_one_to_one_and_prioritizes_identifier_over_sequence(tmp_path):
    path = tmp_path / "original.fasta"
    path.write_text(">H scheme=Kabat\n vvvv\n>other scheme=EU\nAAAA\n>L\nCCCC")
    record, note = _fasta_record(path, "version", {"H": "AAAA", "L": "CCCC"})
    assert record == {
        "source": "version",
        "chains": {"H": "VVVV", "L": "CCCC"},
        "scheme": "Kabat",
        "incomplete_numbering": True,
    }
    assert note is None
    path.write_text(">H\nAAAA")
    with pytest.raises(ValueError):
        _fasta_record(path, "version", {"H": "AAAA", "L": "AAAA"})


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (("H scheme=IMGT", "L scheme=Chothia"), "mixed"),
        (("H scheme=unrecognized", "L"), "unknown"),
        (("H scheme=EU", "L scheme=EU"), "EU"),
        (("H", "L"), None),
    ],
)
def test_only_selected_records_supply_numbering_evidence(tmp_path, headers, expected):
    path = tmp_path / "original.fa"
    path.write_text(f">{headers[0]}\nAAAA\n>{headers[1]}\nCCCC\n>other scheme=Kabat\nTTTT")
    record, _ = _fasta_record(path, "version", {"H": "AAAA", "L": "CCCC"})
    assert record.get("scheme") == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("actor", "session", "verification"),
    [(Actor.AGENT, False, False), (Actor.USER, True, False), (Actor.USER, False, True)],
)
async def test_even_a_granted_tool_cannot_read_the_project_in_restricted_contexts(
    tmp_path, actor, session, verification
):
    controls = ResearchControls(workspace.init_project(tmp_path))
    assert CHECK_CONSTRUCT.name not in default_registry()
    policy = PermissionPolicy()
    policy.grant(
        PermissionClass.READ_FS,
        CHECK_CONSTRUCT.name,
        PermissionScope.PROJECT,
        project_id=controls.ws.project_id,
    )
    ctx = ToolContext[Any](
        store=controls.store,
        session_id=controls.new_session("Research") if session else None,
        actor=actor,
        verification_run=verification,
        project_id=controls.ws.project_id,
        permissions=policy,
    )
    result = await invoke(
        CHECK_CONSTRUCT,
        {"construct_id": new_id(), "prior_revision": None, "scheme": "IMGT"},
        ctx,
    )
    assert result.is_error and "researcher" in result.text()


@pytest.mark.anyio
async def test_project_grant_is_not_extended_to_other_read_tools(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    with pytest.raises(ValueError, match="local project command"):
        await invoke_project(controls, replace(CHECK_CONSTRUCT), {})
