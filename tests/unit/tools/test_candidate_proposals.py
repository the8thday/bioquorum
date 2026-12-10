from dataclasses import replace

import pytest

from bioquorum.application import candidates, materials, programs, research, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Actor
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolRegistry, invoke
from tests.unit.application.test_materials import upload

pytestmark = pytest.mark.anyio


async def test_model_only_proposes_a_selected_measurement_until_owner_confirms(tmp_path):
    ws = workspace.init_project(tmp_path)
    controls = ResearchControls(ws)
    view = candidates.apply(
        controls, dict(op="register_candidate", name="7", source="Plate", prior_revision=None)
    )
    candidate_id = view["candidates"][0]["id"]
    line = await programs.create(controls, "Binding")
    sid = await programs.new_session(controls, line["id"], "Review assay results")
    version = await materials.register(
        controls, line["id"], await upload(controls, sid, b"id,x\n7,5\n"), "vendor_delivery", "Lab"
    )
    data = dict(
        candidate_id=candidate_id,
        property_name="Reading",
        value=5,
        unit="AU",
        method="Assay",
        conditions="Day one",
        material_version_id=version["id"],
        locator="B2",
    )
    name = "propose_candidate_measurement"
    for enabled in [False, True]:
        ws.config["agent"]["candidate_proposals"] = enabled
        reg, policy = ToolRegistry(), PermissionPolicy.allow_all()
        research._project_context(ws, controls.store, sid, reg, policy, ws.agent_options())
        assert (name in reg) is enabled
    ctx = workspace.tool_context(ws, controls.store, sid, policy)
    spec = reg.get(name)
    impostor = await invoke(spec, {**data, "actor": "user"}, ctx)
    assert impostor.is_error
    result = await invoke(spec, data, ctx)
    assert not result.is_error, result.text()
    actual = candidates.snapshot(controls)
    assert not actual["measurements"]
    (proposal,) = actual["proposals"]
    event = controls.store.get(proposal["event_id"])
    assert event is not None and event.actor == Actor.TOOL and event.causation_id
    request = controls.store.get(event.causation_id)
    assert (
        request is not None and request.type == "tool_call_requested" and request.session_id == sid
    )
    blind = replace(ctx, verification_run=True)
    assert (await invoke(spec, data, blind)).is_error
    another = candidates.apply(
        controls,
        {
            "op": "register_candidate",
            "prior_revision": actual["revision"],
            "name": "Second identity",
            "source": "Lab",
        },
    )
    (right,) = [c["id"] for c in another["candidates"] if c["id"] != candidate_id]
    merged = candidates.apply(
        controls,
        {
            "op": "merge",
            "prior_revision": another["revision"],
            "candidate_id": candidate_id,
            "target_id": right,
            "reason": "Owner reconciliation",
        },
    )
    confirmed = candidates.apply(
        controls,
        dict(op="confirm_proposal", prior_revision=merged["revision"], proposal_id=proposal["id"]),
    )
    (measurement,) = confirmed["measurements"]
    assert measurement["value"] == 5 and measurement["material_version_id"] == version["id"]
    assert measurement["resolved_id"] == right
    assert confirmed["proposals"][0]["status"] == "confirmed"
    with pytest.raises(ValueError):
        candidates.apply(
            controls,
            dict(
                op="confirm_proposal",
                prior_revision=confirmed["revision"],
                proposal_id=proposal["id"],
            ),
        )
    foreign_sid = controls.new_session("Separate investigation")
    foreign = workspace.tool_context(ws, controls.store, foreign_sid, policy)
    assert (await invoke(spec, data, foreign)).is_error
    assert len(candidates.snapshot(controls)["proposals"]) == 1
