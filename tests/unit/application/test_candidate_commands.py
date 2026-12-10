from pathlib import Path
from zipfile import ZipFile

import pytest

from bioquorum.application import candidates, workspace
from bioquorum.application.controls import ResearchControls

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/v1/projects/correction.zip"


def send(controls, op, **fields):
    revision = candidates.snapshot(controls)["revision"]
    return candidates.apply(controls, {"op": op, "prior_revision": revision, **fields})


def test_old_project_preserves_sources_but_has_no_candidates(tmp_path):
    with ZipFile(EXAMPLE) as archive:
        archive.extractall(tmp_path)
    controls = ResearchControls(workspace.load(tmp_path))
    view = candidates.snapshot(controls)
    assert view["revision"] is None and view["candidates"] == []
    assert len(view["sources"]["materials"]) == 2 and view["sources"]["runs"]
    assert {r["version"] for r in view["sources"]["materials"]} == {1, 2}


def test_changed_variable_regions_default_to_a_derived_candidate(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    initial = send(controls, "register_candidate", name="Clone seven", source="Intake")
    candidate_id = initial["candidates"][0]["id"]
    simple = dict(candidate_id=candidate_id, chains={"H": "ACDE"}, variable_regions={"VH": "ACD"})
    send(controls, "register_construct", format="Fab", **simple)
    send(controls, "register_construct", format="IgG", **simple)
    changed = dict(chains={"H": "AFDE"}, variable_regions={"VH": "AFD"}, format="Fab")
    result = send(
        controls,
        "register_construct",
        candidate_id=candidate_id,
        variant_name="Clone seven B",
        **changed,
    )
    assert sorted(x["name"] for x in result["candidates"]) == ["Clone seven", "Clone seven B"]
    (derived,) = [x for x in result["candidates"] if x["id"] != candidate_id]
    assert derived["parent_ids"] == [candidate_id]
    assert len(candidates.detail(controls, candidate_id)["constructs"]) == 2
    (derived_record,) = candidates.detail(controls, derived["id"])["constructs"]
    assert derived_record["differences"]
    kept = send(
        controls,
        "register_construct",
        candidate_id=candidate_id,
        override_reason="Owner identifies this as the same clone",
        **changed,
    )
    assert len(kept["candidates"]) == 2 and len(kept["constructs"]) == 4


def test_commands_refuse_stale_or_untrusted_identity_and_secret_fields(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    command = {
        "op": "register_candidate",
        "prior_revision": None,
        "name": "Clone",
        "source": "Index",
    }
    for addition in (
        {"actor": "user"},
        {"project_id": "elsewhere"},
        {"candidate_id": "forged"},
        {"source": "password=private-value"},
    ):
        with pytest.raises(ValueError):
            candidates.apply(controls, {**command, **addition})
    with pytest.raises(ValueError):
        candidates.apply(controls, {"op": "register_candidate", "name": "Clone", "source": "Index"})
    assert not candidates.snapshot(controls)["candidates"]
    candidates.apply(controls, command)
    with pytest.raises(ValueError, match=r"changed|revision|stale|conflict"):
        candidates.apply(controls, command)


def test_old_candidate_id_resolves_to_merged_contents_then_can_be_split(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    left = send(controls, "register_candidate", name="A", source="Intake")["candidates"][0]["id"]
    rows = send(controls, "register_candidate", name="B", source="Partner")["candidates"]
    (right,) = [row["id"] for row in rows if row["name"] == "B"]
    send(controls, "add_alias", candidate_id=left, name="Clone 7", source="Lab A plate")
    conflict = send(controls, "add_alias", candidate_id=right, name="Clone 7", source="Vendor")
    assert conflict["alias_conflicts"]
    send(controls, "merge", candidate_id=left, target_id=right, reason="Owner reviewed inventory")
    merged = candidates.detail(controls, left)
    assert merged["candidate"]["id"] == right
    assert {x["candidate_id"] for x in merged["aliases"]} == {left, right}
    send(controls, "split", candidate_id=left, reason="Different batches confirmed")
    assert candidates.detail(controls, left)["candidate"]["id"] == left


def test_inspects_only_runs_referenced_by_project_ledger(tmp_path):
    with ZipFile(EXAMPLE) as archive:
        archive.extractall(tmp_path)
    controls = ResearchControls(workspace.load(tmp_path))
    initial = send(controls, "register_candidate", name="Clone 3", source="Materials")
    source = initial["sources"]["runs"][0]
    declared = source["values"][0]
    with pytest.raises(LookupError):
        candidates.inspect_run(controls, source["id"])
    recorded = send(
        controls,
        "record_measurement",
        candidate_id=initial["candidates"][0]["id"],
        property_name="Output",
        value=declared["value"],
        unit=declared.get("unit") or "unknown",
        method="Computation",
        run_id=source["id"],
        locator=declared["name"],
        kind="computed",
    )
    details = candidates.inspect_run(controls, source["id"])
    assert details["values"] and details["code"]
    seq_source = next(m for m in initial["sources"]["materials"] if m["content_available"])
    final = send(
        controls,
        "register_construct",
        candidate_id=recorded["candidates"][0]["id"],
        format="Fab",
        chains={"H": "ACDE"},
        material_version_id=seq_source["id"],
    )
    assert final["constructs"][0]["material_version_id"] == seq_source["id"]


def test_racing_connections_report_an_edit_conflict(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from bioquorum.application.controls import ConflictError

    ws = workspace.init_project(tmp_path)
    clients = [ResearchControls(ws), ResearchControls(workspace.load(tmp_path))]
    ready = Barrier(2)
    for client in clients:
        append = client.store.append_chain

        def synchronized(*args, original=append, **kwargs):
            ready.wait(timeout=5)
            return original(*args, **kwargs)

        monkeypatch.setattr(client.store, "append_chain", synchronized)
    command = {"op": "register_candidate", "prior_revision": None, "source": "Log", "name": "Clone"}
    with ThreadPoolExecutor(max_workers=2) as executor:
        writes = [executor.submit(candidates.apply, client, command) for client in clients]
    errors = [write.exception() for write in writes if write.exception()]
    assert len(errors) == 1 and isinstance(errors[0], ConflictError)
    assert len(candidates.snapshot(clients[0])["candidates"]) == 1


def test_invalid_command_explains_fields_without_echoing_user_data(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    raw = "Private specimen text"
    with pytest.raises(ValueError) as invalid:
        candidates.apply(controls, {"op": "absent", "name": raw, "prior_revision": None})
    assert raw not in str(invalid.value)
    assert not candidates.snapshot(controls)["candidates"]


def test_changed_region_labels_require_owner_identity_reason(tmp_path):
    controls = ResearchControls(workspace.init_project(tmp_path))
    cid = send(controls, "register_candidate", name="C", source="Register")["candidates"][0]["id"]
    send(
        controls,
        "register_construct",
        candidate_id=cid,
        format="Fab",
        chains={"H": "ACDE"},
        variable_regions={"VH": "ACD"},
    )
    with pytest.raises(ValueError, match=r"reason|variable regions"):
        send(
            controls,
            "register_construct",
            candidate_id=cid,
            format="IgG",
            chains={"H": "ACDE"},
            variable_regions={"heavy": "ACD"},
        )
    assert len(candidates.snapshot(controls)["candidates"]) == 1


def test_settings_can_enable_proposals_and_restore_the_frozen_profile(tmp_path):
    from bioquorum.application import settings

    ws = workspace.init_project(tmp_path)
    controls = ResearchControls(ws)
    assert not ws.agent_options().candidate_proposals
    assert "candidate_proposals" not in workspace.profile_settings("recommended")
    assert "candidate_proposals" not in workspace.profile_settings("minimal")
    result = settings.save(
        controls,
        settings.SettingsEdit(revision=None, patch={"agent": {"candidate_proposals": True}}),
    )
    assert result["agent"]["candidate_proposals"] and result["profile"]["name"] == "custom"
    restored = settings.save(
        controls,
        settings.SettingsEdit(
            revision=result["revision"], patch={"profile": {"name": "recommended"}}
        ),
    )
    assert not restored["agent"]["candidate_proposals"]
    ws.config = {"profile": {"name": "minimal"}, "agent": {"candidate_proposals": True}}
    assert not ws.agent_options().candidate_proposals
