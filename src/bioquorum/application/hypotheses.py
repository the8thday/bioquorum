"""Save and read versioned hypothesis rankings against fixed program evidence."""

from functools import cache

from bioquorum.application.comparisons import claim_evidence, frozen_arm_evidence
from bioquorum.application.controls import ConflictError, ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.hypotheses import HypothesisEdit
from bioquorum.core.hypothesis_history import DECISIONS, evidence, records, visible
from bioquorum.core.ids import new_id
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.review.binding import ground_claim, render
from bioquorum.storage import programs
from bioquorum.tools import ToolContext, ToolResult, ToolSpec


def _interpretations(
    controls: ResearchControls, events: list[ev.Event], sources: dict[str, dict]
) -> None:
    """A saved interpretation cannot disclose text through an unresolved evidence reference."""
    bounds = {e.session_id: e.seq for e in events if e.session_id}
    members = frozenset(bounds)
    measured_runs = {
        row["details"]["run_id"] for row in sources.values() if row["type"] == "run_finished"
    }

    @cache
    def scoped_history(sid: str) -> list[ev.Event]:
        return controls.store.history(sid, members=members, to_seq=bounds[sid])

    for event in events:
        if event.type in DECISIONS:
            # Link to the frozen claim revision; its text has a separate, scoped evidence view.
            details = sources[event.id]["details"]
            details["claims"] = [
                {k: v for k, v in c.items() if k != "text"} for c in details["claims"]
            ]
        if event.type != "claim_extracted" or event.session_id is None:
            continue
        claim = ev.ClaimExtracted.model_validate(event.payload)
        stream = scoped_history(event.session_id)
        basis = claim_evidence(stream, claim)
        basis.values = {
            name: value for name, value in basis.values.items() if value.run_id in measured_runs
        }
        grounded = ground_claim(claim.text, basis)
        bound = [
            b.ref for b in grounded.bindings if b.ok and b.ref is not None and b.ref in claim.refs
        ]
        unresolved = len(grounded.bindings) - len(bound) + len(grounded.unbound)
        if not any(e.id == claim.source_event_id and e.seq < event.seq for e in stream):
            unresolved = max(1, unresolved)
            bound = []
        details = sources[event.id]["details"]
        details.update(
            text="The original interpretation contains an unresolved reference or measurement."
            if unresolved
            else render(claim.text, basis),
            refs=[r.model_dump(mode="json") for r in bound],
            unresolved_bindings=unresolved,
        )


def _sources(controls: ResearchControls, events: list[ev.Event]) -> dict[str, dict]:
    sources = evidence(events)
    _interpretations(controls, events, sources)
    if any(row["type"] == "comparison_arm_finished" for row in sources.values()):
        frozen_arm_evidence(controls.store, events, sources)
    return sources


def history(controls: ResearchControls, events: list[ev.Event]) -> list[dict]:
    """Resolve each historical record with the membership and measurement window it actually saw."""

    @cache
    def at_cutoff(cutoff: str) -> dict[str, dict]:
        return _sources(controls, visible(events, cutoff))

    return records(events, at_cutoff)


def index(controls: ResearchControls, pid: str, *, cutoff: str | None = None) -> dict:
    project = controls.ws.project_id
    programs.show(controls.store.db, project, pid)
    events = visible(programs.event_log(controls.store.db, project, pid), cutoff)
    return {
        "cutoff": events[-1].id,
        "evidence": list(_sources(controls, events).values()),
        "records": history(controls, events),
        "model_assistance_enabled": controls.ws.agent_options().hypothesis_assistance,
    }


async def save(
    controls: ResearchControls, pid: str, edit: HypothesisEdit, hid: str | None = None
) -> dict:
    check_recordable_json(edit.model_dump(mode="json"))
    hypothesis_id = hid or new_id()
    if bool(hid) != bool(edit.prior_revision):
        raise ValueError("Only revisions can name the previous ranking")

    async def record(args: HypothesisEdit, ctx: ToolContext[None]) -> ToolResult:
        previous = (
            programs.record(ctx.store.db, controls.ws.project_id, pid, args.prior_revision)
            if args.prior_revision
            else None
        )
        number = 1 + (
            previous.payload["round"]
            if previous and previous.type == "hypothesis_ranking_recorded"
            else 0
        )
        next_rank = 0
        hypotheses = []
        for h in args.hypotheses:
            if h.status == "active":
                next_rank += 1
            hypotheses.append(
                h.model_copy(update={"rank": h.rank or next_rank if h.status == "active" else None})
            )
        normalized = args.model_copy(
            update={
                "hypotheses": hypotheses,
                "stop_reason": args.stop_reason
                or ("round_limit" if number == args.max_rounds else None),
            }
        )
        payload = ev.HypothesisRankingRecorded(
            project_id=controls.ws.project_id,
            program_id=pid,
            hypothesis_id=hypothesis_id,
            round=number,
            edit=normalized,
        )
        event = ctx.store.append(
            payload, session_id=None, actor=Actor.USER, causation_id=ctx.requested_event_id
        )
        return ToolResult.text(event.id)

    action = ToolSpec[None](
        "save_hypothesis_ranking",
        "Save a researcher's predictions against frozen evidence.",
        record,
        PermissionClass.WRITE_FS,
        args_model=HypothesisEdit,
    )
    try:
        await invoke_project(controls, action, edit.model_dump(mode="json"))
    except ValueError as exc:
        if "changed; refresh" in str(exc):
            raise ConflictError(str(exc)) from exc
        raise
    return next(r for r in index(controls, pid)["records"] if r["id"] == hypothesis_id)
