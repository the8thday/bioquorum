"""Verify the public submission boundary before and after request validation."""

import pytest

from bioquorum.application.controls import ResearchControls
from bioquorum.application.workspace import init_project
from bioquorum.core import events as ev


@pytest.mark.anyio
async def test_invalid_submission_is_atomic_and_a_corrected_plan_keeps_its_receipt(tmp_path):
    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Requests")
    before = controls.require_session(sid)
    with pytest.raises(ValueError, match="plan steps"):
        controls.submit(sid, "Compare", steps=[" "])
    with pytest.raises(ValueError, match="registered files"):
        controls.submit(sid, "Compare", attachments=["absent"])
    assert controls.require_session(sid) == before
    assert not controls.tasks

    receipt = controls.submit(
        sid, "  Compare  ", steps=["  Read evidence  "], permission_mode="ask"
    )
    pending = controls.pending(controls.require_session(sid))
    assert pending and pending[0].id == receipt.id
    request = receipt.parsed()
    assert isinstance(request, ev.TurnRequested)
    assert request.question == "Compare" and request.permission_mode == "ask"
    assert pending[1].steps == ["Read evidence"] and pending[1].plan_id == request.plan_id
    assert not controls.tasks
    await controls.decide_plan(sid, receipt.id, approve=False)
    assert controls.pending(controls.require_session(sid)) is None
