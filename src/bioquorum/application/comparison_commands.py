"""Researcher commands for planning and inspecting method comparisons."""

from bioquorum.application import comparisons, record, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.comparison import ComparisonSpec
from bioquorum.core.enums import Actor, PermissionScope
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.tools import ToolContext, invoke
from bioquorum.tools.comparisons import plan_comparison_spec


async def plan(controls: ResearchControls, sid: str, spec: ComparisonSpec) -> dict:
    controls.require_active_session(sid)
    if controls.demo:
        raise ValueError("Open a research project to plan a comparison")
    controls.ensure_idle()
    tool = plan_comparison_spec()
    ws = controls.ws
    policy = workspace.default_permissions(ws, allow=[], servers=[])
    ctx = ToolContext(
        store=controls.store,
        session_id=sid,
        actor=Actor.USER,
        permissions=policy,
        project_id=ws.project_id,
        classification=ws.classification,
        workdir=ws.root,
        cas=ws.cas(),
    )
    policy.grant(
        tool.permission, tool.target_of(spec, ctx), PermissionScope.SESSION, session_id=sid
    )
    result = await invoke(tool, spec.model_dump(mode="json"), ctx)
    if result.is_error:
        raise ValueError(result.text())
    return comparisons.comparison_record(controls.store, sid, result.text())


def inspect_run(controls: ResearchControls, sid: str, comparison_id: str, run_id: str) -> dict:
    controls.check_session(sid)
    entry = comparisons.comparison_record(controls.store, sid, comparison_id)
    if entry["spec"]["run_id"] == run_id:
        run_session = sid
    else:
        row = next((row for row in entry["rows"] if row["run_id"] == run_id), None)
        if not row or not row.get("session_id"):
            raise LookupError("Run does not belong to this comparison")
        run_session = row["session_id"]
    controls.check_session(run_session)
    data = record.run_details(controls.store.history(run_session), run_id)
    check_recordable_json(data)
    return data
