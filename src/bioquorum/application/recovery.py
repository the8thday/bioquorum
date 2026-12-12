"""Reconstruct interruption checkpoints and close unfinished operations after restart."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.core.review_record import answer_reviews
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolContext, ToolRegistry
from bioquorum.tools.invoke import invoke_by_name

if TYPE_CHECKING:
    from bioquorum.application.controls import ResearchControls


@dataclass
class Checkpoint:
    request: ev.Event
    plan: ev.PlanProposed | None
    events: list[ev.Event]
    answer_id: str | None
    reviewed: bool
    uncertain: dict[str, str]


def checkpoint(events: list[ev.Event]) -> Checkpoint | None:
    start = next((e for e in reversed(events) if e.type == "turn_requested"), None)
    if not start:
        return None
    tail = [e for e in events if e.seq > start.seq]
    state = None
    plan = None
    approved = False
    answer = None
    called = {}
    uncertain = {}
    for e in tail:
        p = e.parsed()
        if isinstance(p, ev.PlanProposed):
            plan = p
        elif isinstance(p, ev.PlanApproved):
            approved = plan is not None and p.plan_id == plan.plan_id
        elif isinstance(p, ev.TurnStarted | ev.TurnResumed):
            state = "running"
            if isinstance(p, ev.TurnResumed):
                for call_id in p.checked_calls:
                    uncertain.pop(call_id, None)
        elif isinstance(p, ev.TurnFinished):
            state = p.outcome
        elif isinstance(p, ev.UserMessage):
            if state == "interrupted" and e.actor is Actor.USER:
                return None
            answer = None
        elif isinstance(p, ev.AssistantMessage):
            answer = None if p.message.tool_calls() else e.id
        elif isinstance(p, ev.ToolCallRequested):
            called[p.call_id] = p.tool
        elif (
            isinstance(p, ev.ToolCallFailed)
            and p.call_id in called
            and ("previous process exited" in p.error.lower() or p.error == "Research stopped")
        ):
            uncertain[p.call_id] = p.tool
    if state != "interrupted" or (start.payload.get("plan_id") and not approved):
        return None
    review = answer_reviews(tail).get(answer) if answer else None
    reviewed = bool(review and review.review_id)
    return Checkpoint(start, plan, tail, answer, reviewed, uncertain)


async def recover_turns(controls: ResearchControls) -> None:
    """Close incomplete turns left by an earlier process, without re-executing anything."""
    for row in controls.sessions():
        sid = row["id"]
        events = controls.require_session(sid)
        pending = controls.pending(events)
        ended = set()
        for item in events:
            payload = item.parsed()
            if isinstance(payload, ev.TurnFinished):
                ended.add(payload.turn_id)
            elif isinstance(payload, ev.TurnResumed):
                ended.discard(payload.turn_id)
        for e in events:
            if (
                isinstance(e.parsed(), ev.TurnRequested)
                and e.id not in ended
                and (pending is None or pending[0].id != e.id)
            ):
                await recover_calls(controls, sid, events[e.seq + 1 :])
                controls._finish(sid, e.id, "interrupted", "The previous process exited.")


async def recover_literature(controls: ResearchControls) -> None:
    """Close an interrupted child log without running the literature tools again."""
    from bioquorum.agent.literature import usage

    for row in controls.sessions():
        sid = row["id"]
        events = controls.require_session(sid)
        closed = {p.task_id for e in events if isinstance(p := e.parsed(), ev.LiteratureFinished)}
        for event in events:
            payload = event.parsed()
            if isinstance(payload, ev.LiteratureStarted) and payload.task_id not in closed:
                child = controls.store.read(payload.task_id)
                await recover_calls(controls, payload.task_id, child)
                controls._append(
                    sid,
                    (
                        ev.SubtaskFinished
                        if isinstance(payload, ev.SubtaskStarted)
                        else ev.LiteratureFinished
                    )(
                        task_id=payload.task_id,
                        parent_call_id=payload.parent_call_id,
                        outcome="cancelled",
                        prefetched=payload.prefetched,
                        reason="Previous process exited.",
                        **usage(controls.store.read(payload.task_id)),
                    ),
                    Actor.SYSTEM,
                    event.id,
                )


async def recover_verification(controls: ResearchControls) -> None:
    """Record an inconclusive result when a local verification process has exited."""
    project_history = controls.store.read(
        None,
        types=(
            "recompute_started",
            "recompute_finished",
            "tool_call_finished",
            "tool_call_failed",
        ),
    )
    terminal = {
        e.payload["recompute_id"] for e in project_history if e.type == "recompute_finished"
    }
    closed_calls = {
        e.payload["call_id"]
        for e in project_history
        if e.type in ("tool_call_finished", "tool_call_failed")
    }
    for event in project_history:
        if event.type != ev.RecomputeStarted.event_type:
            continue
        start = ev.RecomputeStarted.model_validate(event.payload)
        if start.project_id != controls.ws.project_id or start.recompute_id in terminal:
            continue
        history = controls.require_session(start.session_id)
        await recover_calls(controls, start.session_id, history)
        note = "The previous process exited before completing the recalculation."
        endings: list[ev.EventPayload] = [
            ev.RecomputeFinished(
                project_id=start.project_id,
                program_id=start.program_id,
                material_version_id=start.material_version_id,
                recompute_id=start.recompute_id,
                status="failed",
                reason=note,
            )
        ]
        requested = controls.store.get(history[0].causation_id) if history[0].causation_id else None
        call = requested.parsed() if requested else None
        if (
            isinstance(call, ev.ToolCallRequested)
            and call.tool == "recompute_material"
            and call.call_id not in closed_calls
        ):
            endings.append(ev.ToolCallFailed(call_id=call.call_id, tool=call.tool, error=note))
        controls.store.append_chain(
            endings, session_id=None, actor=Actor.SYSTEM, causation_id=event.id
        )
    for row in controls.sessions():
        sid = row["id"]
        events = controls.require_session(sid)
        reruns = {p.rerun_id for e in events if isinstance(p := e.parsed(), ev.RerunFinished)}
        replications = {
            p.replication_id for e in events if isinstance(p := e.parsed(), ev.ReplicationFinished)
        }
        closed_arms = {
            e.payload["attempt_id"] for e in events if e.type == "comparison_arm_finished"
        }
        for event in events:
            p = event.parsed()
            if isinstance(p, ev.ComparisonArmStarted) and p.attempt_id not in closed_arms:
                from bioquorum.application.comparison_execution import recover_idle_arm

                await recover_idle_arm(controls, sid, event)
            note = "The previous process exited before completing the comparison."
            if isinstance(p, ev.RerunStarted) and p.rerun_id not in reruns and p.claim_id:
                await recover_calls(controls, sid, events[event.seq + 1 :])
                controls._append(
                    sid,
                    ev.RerunFinished(
                        rerun_id=p.rerun_id,
                        matched=False,
                        details={
                            "claim_id": p.claim_id,
                            "outcome": "inconclusive",
                            "runs": [{"reason": note}],
                        },
                    ),
                    Actor.SYSTEM,
                    event.id,
                )
            elif isinstance(p, ev.ReplicationStarted) and p.replication_id not in replications:
                await recover_calls(
                    controls, p.blind_session_id, controls.require_session(p.blind_session_id)
                )
                controls._append(
                    sid,
                    ev.ReplicationFinished(
                        replication_id=p.replication_id,
                        claim_id=p.claim_id,
                        outcome="inconclusive",
                        note=note,
                    ),
                    Actor.SYSTEM,
                    event.id,
                )


async def recover_calls(controls: ResearchControls, sid: str, events: list[ev.Event]) -> None:
    reason = "The previous process exited."
    models: dict[str, tuple[str, ev.ModelCallStarted]] = {}
    tools: dict[str, tuple[str, str]] = {}
    runs: dict[str, str] = {}
    requests: dict[str, tuple[str, ev.PermissionRequested]] = {}
    for e in events:
        p = e.parsed()
        if isinstance(p, ev.ModelCallStarted):
            models[p.call_id] = (e.id, p)
        elif isinstance(p, ev.ModelCallFinished | ev.ModelCallFailed):
            models.pop(p.call_id, None)
        elif isinstance(p, ev.AssistantMessage):
            for call in p.message.tool_calls():
                tools[call.call_id] = (e.id, call.name)
        elif isinstance(p, ev.ToolCallRequested):
            tools[p.call_id] = (e.id, p.tool)
        elif isinstance(p, ev.ToolCallFinished | ev.ToolCallFailed):
            tools.pop(p.call_id, None)
        elif isinstance(p, ev.RunStarted):
            runs[p.run_id] = e.id
        elif isinstance(p, ev.RunFinished | ev.RunFailed | ev.RunCancelled | ev.RunTimedOut):
            runs.pop(p.run_id, None)
        elif isinstance(p, ev.PermissionRequested):
            requests[p.request_id] = (e.id, p)
        elif isinstance(p, ev.PermissionDecided):
            requests.pop(p.request_id, None)
    for start, model in models.values():
        controls._append(
            sid,
            ev.ModelCallFailed(
                call_id=model.call_id,
                provider=model.provider,
                model=model.model,
                role=model.role,
                error=reason,
            ),
            Actor.SYSTEM,
            start,
        )
    for run_id, start in runs.items():
        controls._append(sid, ev.RunCancelled(run_id=run_id), Actor.SYSTEM, start)
    for start, request in requests.values():
        controls._append(
            sid,
            ev.PermissionDecided(
                request_id=request.request_id,
                permission=request.permission,
                target=request.target,
                granted=False,
            ),
            Actor.SYSTEM,
            start,
        )
    if tools:
        ctx = ToolContext(store=controls.store, session_id=sid, permissions=PermissionPolicy())
        registry = ToolRegistry()
        for call_id, (start, name) in tools.items():
            await invoke_by_name(
                registry,
                name,
                {},
                ctx,
                call_id=call_id,
                causation_id=start,
                skip_reason=reason,
            )
