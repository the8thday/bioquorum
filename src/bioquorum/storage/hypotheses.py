"""Check frozen evidence and the prior ranking inside the event write transaction."""

import json

from sqlalchemy import literal_column, select
from sqlalchemy.engine import Connection

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.core.hypothesis_history import DECISIONS, JUDGMENTS, evidence, visible
from bioquorum.storage import db


def _validate_suggestion(conn: Connection, p: ev.HypothesisRankingRecorded) -> None:
    edit = p.edit
    table = db.events
    scope = (
        table.c.session_id.is_(None),
        table.c.payload["tool"].as_string() == "suggest_hypotheses",
        table.c.payload["call_id"].as_string() == edit.suggestion_call_id,
    )
    requested = conn.execute(
        select(table.c.id, table.c.payload).where(
            *scope, table.c.type == "tool_call_requested", table.c.actor == Actor.USER.value
        )
    ).one_or_none()
    if requested:
        args = requested.payload["args"]
        expected = {
            "program_id": p.program_id,
            "question": edit.question,
            "cutoff": edit.cutoff,
            "hypothesis_id": p.hypothesis_id if edit.prior_revision else None,
            "prior_revision": edit.prior_revision,
        }
        if all(args.get(k) == v for k, v in expected.items()):
            finished = conn.scalar(
                select(table.c.payload).where(
                    *scope,
                    table.c.type == "tool_call_finished",
                    table.c.actor == Actor.TOOL.value,
                    table.c.causation_id == requested.id,
                )
            )
            if finished:
                result = ev.ToolCallFinished.model_validate(finished).result
                if not result.is_error:
                    receipt = json.loads(result.text())
                    if (
                        isinstance(receipt, dict)
                        and receipt.get("suggestion_call_id") == edit.suggestion_call_id
                        and receipt.get("model_call_id")
                    ):
                        return
    raise ValueError(
        "The model suggestion receipt does not match this research line, cutoff and prior revision"
    )


def validate_ranking(
    conn: Connection, p: ev.HypothesisRankingRecorded, sid: str | None, actor: Actor
) -> None:
    from bioquorum.storage.events import _from_row
    from bioquorum.storage.programs import _program_events

    active = conn.scalar(
        select(db.programs.c.status).where(
            db.programs.c.id == p.program_id, db.programs.c.project_id == p.project_id
        )
    )
    if active != "active" or actor is not Actor.USER or sid is not None:
        raise ValueError("An active research line and researcher command are required")
    query = (
        select(db.events)
        .where(_program_events(p.project_id, p.program_id))
        .order_by(literal_column("rowid"))
    )
    timeline = [_from_row(row) for row in conn.execute(query)]
    edit = p.edit
    if edit.suggestion_call_id:
        _validate_suggestion(conn, p)
    before = visible(timeline, edit.cutoff)
    allowed = evidence(before)
    if not edit.cited() <= allowed.keys() or not set(edit.revealed) <= allowed.keys():
        raise ValueError("Each reference must be visible at the selected research-line cutoff")
    if (
        edit.decision_revision
        and allowed.get(edit.decision_revision, {}).get("type") not in DECISIONS
    ):
        raise ValueError("Select a decision revision visible at this cutoff")
    current = visible(timeline)
    if allowed.keys() != evidence(current).keys():
        raise ValueError("Available evidence changed; refresh before saving this ranking")
    previous = next(
        (
            e
            for e in reversed(current)
            if e.type == p.event_type and e.payload["hypothesis_id"] == p.hypothesis_id
        ),
        None,
    )
    if edit.prior_revision != (previous.id if previous else None):
        raise ValueError("Ranking revision changed; refresh before saving")
    if (p.round == edit.max_rounds and edit.stop_reason is None) or p.round > edit.max_rounds:
        raise ValueError("The agreed round limit was reached")
    if p.round != edit.max_rounds and edit.stop_reason == "round_limit":
        raise ValueError("The agreed round limit has not been reached")
    if not previous:
        if p.round != 1 or edit.revealed or any(h.status != "active" for h in edit.hypotheses):
            raise ValueError(
                "An initial ranking starts with competing active predictions and no reveal"
            )
        return
    old = ev.HypothesisRankingRecorded.model_validate(previous.payload)
    prior = old.edit
    if prior.stop_reason or p.round != old.round + 1:
        raise ValueError("This ranking is stopped or its round is inconsistent")
    if (edit.question, edit.max_rounds, edit.decision_revision) != (
        prior.question,
        prior.max_rounds,
        prior.decision_revision,
    ):
        raise ValueError("Keep the original decision, question and agreed round limit")
    if previous.id not in {e.id for e in before}:
        raise ValueError("A revision cutoff must follow the previous prediction")
    old_items = {h.key: h for h in prior.hypotheses}
    items = {h.key: h for h in edit.hypotheses}
    if not old_items.keys() <= items.keys():
        raise ValueError("Keep earlier explanations; mark a retired explanation withdrawn")
    earlier = evidence(visible(timeline, previous.id))
    newly_cited = edit.cited() - earlier.keys()
    new_observations = {ref for ref in newly_cited if allowed[ref]["type"] not in JUDGMENTS}
    if not new_observations <= set(edit.revealed) or (newly_cited and not edit.revealed):
        raise ValueError("Explicitly reveal the new observations used to revise these predictions")
    if not any(h.status == "active" for h in edit.hypotheses) and not edit.stop_reason:
        raise ValueError("Record a stopping reason when every explanation is withdrawn")
    if edit.revealed:
        if any(k in earlier for k in edit.revealed):
            raise ValueError(
                "Revealed evidence must have become visible after the previous ranking"
            )
        if any(allowed[k]["type"] in JUDGMENTS for k in edit.revealed):
            raise ValueError("Reveal an observation, source or material revision")
    else:
        added = items.keys() - old_items.keys()
        if not added and edit.stop_reason is None:
            raise ValueError("Reveal a new observation, add a missing explanation or record a stop")
        # An amendment can insert a previously omitted explanation but cannot rewrite earlier predictions.
        # Unranked withdrawals may move when a client orders by rank. Their
        # content and status are still frozen, like all existing predictions.
        keys = [k for k, h in old_items.items() if h.status == "active"]
        active = [k for k, h in items.items() if k in old_items and h.status == "active"]
        if active != keys or any(
            items[k].model_dump(exclude={"rank"}) != old_items[k].model_dump(exclude={"rank"})
            for k in old_items
        ):
            raise ValueError("Revising prior predictions requires a newly revealed observation")
        for i, left in enumerate(keys):
            for right in keys[i + 1 :]:
                if (old_items[left].rank == old_items[right].rank) != (
                    items[left].rank == items[right].rank
                ):
                    raise ValueError(
                        "Changing an existing tie requires a newly revealed observation"
                    )


def child_history_before(database: db.Database, sid: str, closing_id: str) -> list[ev.Event]:
    """Return a comparison child's immutable execution prefix at arm closure."""
    from bioquorum.storage.events import _from_row

    table = db.events
    boundary = (
        select(literal_column("rowid"))
        .select_from(table)
        .where(table.c.id == closing_id)
        .scalar_subquery()
    )
    query = (
        select(table)
        .where(
            table.c.session_id == sid,
            literal_column("rowid") < boundary,
            table.c.type.in_(
                (
                    "tool_call_requested",
                    "run_started",
                    "run_finished",
                    "run_failed",
                    "run_cancelled",
                    "run_timed_out",
                )
            ),
        )
        .order_by(table.c.seq)
    )
    with database.connect() as conn:
        return [_from_row(row) for row in conn.execute(query)]
