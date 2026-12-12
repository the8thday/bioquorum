"""Validate and record questions and plans before starting a research turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bioquorum.application import research
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, ModelRole
from bioquorum.core.ids import new_id
from bioquorum.core.messages import Message
from bioquorum.policy.secrets import redact
from bioquorum.review.modeljson import ReviewModelError, parse_json

if TYPE_CHECKING:
    from bioquorum.application.controls import ResearchControls


def pending(events: list[ev.Event]) -> tuple[ev.Event, ev.PlanProposed] | None:
    turns = {}
    pending = None
    for event in events:
        payload = event.parsed()
        if isinstance(payload, ev.TurnRequested):
            turns[event.id] = event
        elif isinstance(payload, ev.PlanProposed) and event.causation_id in turns:
            pending = (turns[event.causation_id], payload)
        elif pending and (
            (
                isinstance(payload, (ev.PlanApproved, ev.PlanAbandoned))
                and payload.plan_id == pending[1].plan_id
            )
            or (
                isinstance(payload, (ev.TurnStarted, ev.TurnFinished))
                and payload.turn_id == pending[0].id
            )
        ):
            pending = None
    return pending


async def draft_plan(
    controls: ResearchControls, sid: str, question: str, cause: str
) -> ev.PlanDrafted:
    completion = await controls.make_client(controls.ws, controls.store).complete(
        ModelRole.PLANNER,
        [
            Message.system(
                'Propose a concise research plan. Return JSON {"steps":["..."]} with 1 to 12 short steps.'
                + "".join("\n\n" + text for text in research.instruction_context(controls.ws))
            ),
            Message.user(question),
        ],
        session_id=sid,
        classification=controls.ws.classification,
        causation_id=cause,
    )
    try:
        steps = parse_json(completion.message.text()).get("steps")
    except (ValueError, ReviewModelError):
        raise ValueError("The planner returned an invalid draft") from None
    if (
        not isinstance(steps, list)
        or not 1 <= len(steps) <= 12
        or any(not isinstance(step, str) or not 1 <= len(step.strip()) <= 600 for step in steps)
    ):
        raise ValueError("The planner returned an invalid draft")
    return ev.PlanDrafted(
        question=question,
        model=str(completion.route.spec),
        steps=[redact(step.strip()) for step in steps],
    )


def record_request(
    controls: ResearchControls,
    sid: str,
    events: list[ev.Event],
    question: str,
    *,
    steps: list[str] | None,
    worker_model: str | None,
    references: list[ev.TurnReference] | None,
    attachments: list[str] | None,
    reasoning_effort: ev.ReasoningEffort | None,
    permission_mode: ev.PermissionMode | None,
    request_id: str | None,
) -> ev.Event:
    """Check the complete request before writing the turn and any dependent events."""
    if worker_model is not None:
        if controls.demo:
            raise ValueError("The offline example uses its recorded models")
        controls.model_router().select_worker(
            worker_model, controls.ws.classification, session_id=sid
        )
    if reasoning_effort is not None:
        if controls.demo:
            raise ValueError("The offline example uses its recorded models")
        target = worker_model or controls.default_worker()
        if target is None or not controls.ws.models_config().supports_reasoning_effort(target):
            raise ValueError("The selected research model does not accept a reasoning effort")
    if permission_mode is not None and controls.demo:
        raise ValueError("The offline example uses its recorded permissions")
    if attachments:
        available = {
            e.payload["file_id"]
            for e in controls.store.history(sid)
            if e.type == ev.FileRegistered.event_type
        }
        if controls.demo or len(attachments) > 8 or set(attachments) - available:
            raise ValueError("Choose up to eight registered files from this session")
    if references:
        from bioquorum.agent.context import reference_text
        from bioquorum.application.first_pass import valid_followup

        history = controls.store.history(sid)
        options = controls.ws.agent_options()
        if len(references) > 8 or not (
            options.references
            or (options.first_pass and all(valid_followup(history, item) for item in references))
        ):
            raise ValueError("Enable references and select at most eight items")
        from bioquorum.application.artifacts import resolve_selection

        references = [resolve_selection(controls, sid, item) for item in references]
        for item in references:
            reference_text(history, item, load_event=controls.store.get)
    question = question.strip()
    if not question or len(question) > 12000:
        raise ValueError("Enter a question between 1 and 12000 characters")
    if research.literature_request(question) is not None:
        if steps is not None:
            raise ValueError("Use /literature in a direct turn")
        if not controls.ws.agent_options().literature_subtasks:
            raise ValueError("Enable literature_subtasks before using /literature")
    question = redact(question)
    if steps is not None:
        steps = [redact(step.strip()) for step in steps]
        if not 1 <= len(steps) <= 12 or any(not step or len(step) > 600 for step in steps):
            raise ValueError("Enter 1 to 12 plan steps, each at most 600 characters")
    if controls.demo:
        from bioquorum.application.demo import check_request

        check_request(controls.store.history(sid), question, steps)
    plan_id = new_id() if steps else None
    turn = controls._append(
        sid,
        ev.TurnRequested(
            question=question,
            request_id=request_id,
            plan_id=plan_id,
            worker_model=worker_model,
            references=references or [],
            attachments=list(dict.fromkeys(attachments or [])),
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
        ),
        Actor.USER,
        events[-1].id,
    )
    history = controls.store.history(sid) if references else events
    answered = {e.payload["request_id"] for e in history if e.type == "clarification_answered"}
    for item in references or ():
        if (
            item.kind == "activity"
            and item.id not in answered
            and any(e.id == item.id and e.type == "clarification_requested" for e in history)
        ):
            controls._append(
                sid,
                ev.ClarificationAnswered(request_id=item.id, turn_id=turn.id),
                Actor.USER,
                turn.id,
            )
            answered.add(item.id)
    if plan_id and steps:
        controls._append(sid, ev.PlanProposed(plan_id=plan_id, steps=steps), Actor.USER, turn.id)
    return turn
