"""Resolve a research line's contemporaneous evidence in event commit order."""

from collections.abc import Callable
from typing import Any

from bioquorum.core import events as ev
from bioquorum.core.coverage import RETRIEVAL

_EVIDENCE_FIELDS = {
    "decision_recorded": ("text", "decision_id", "claims"),
    "decision_revised": ("text", "decision_id", "claims", "prior_revision"),
    "material_registered": ("source", "kind", "upload_event_id"),
    "material_superseded": ("source", "reason", "prior_version_id", "upload_event_id"),
    "material_withdrawn": ("reason", "version_id"),
    "institutional_revision_imported": ("metadata", "prior_version_id", "ref"),
    "claim_extracted": ("text", "refs", "kind", "claim_id", "source_event_id"),
    "claim_status_changed": ("claim_id", "to_status", "trigger"),
    "claim_review_flagged": ("claim_id", "material_version_id"),
    "claim_review_cleared": ("claim_id", "material_version_id", "replacement_claim_id"),
    "comparison_arm_finished": ("comparison_id", "arm", "attempt_id", "run_id", "error"),
}
DECISIONS = {"decision_recorded", "decision_revised"}
JUDGMENTS = DECISIONS | {
    "claim_extracted",
    "claim_status_changed",
    "claim_review_flagged",
    "claim_review_cleared",
}


def visible(events: list[ev.Event], cutoff: str | None = None) -> list[ev.Event]:
    """A session attached tomorrow cannot reveal its older entries in yesterday's window."""
    if cutoff is not None:
        position = next((i for i, e in enumerate(events) if e.id == cutoff), None)
        if position is None:
            raise ValueError("Unknown evidence cutoff in this research line")
        events = events[: position + 1]
    members = {e.payload["session_id"] for e in events if e.type == "session_attached"}
    result = [e for e in events if e.session_id is None or e.session_id in members]
    if not result or (cutoff is not None and result[-1].id != cutoff):
        raise ValueError("Evidence cutoff was not visible in this research line")
    return result


def evidence(events: list[ev.Event]) -> dict[str, dict[str, Any]]:
    rows = {}
    retrieval = set()
    observed_runs = set()
    for event in events:
        p = event.payload
        label = event.type.replace("_", " ")
        if event.type == "tool_call_requested":
            if p["permission"] in RETRIEVAL:
                retrieval.add((event.session_id, p["call_id"]))
            continue
        if event.type == "run_started":
            if not p.get("synthetic"):
                observed_runs.add((event.session_id, p["run_id"]))
            continue
        if event.type in _EVIDENCE_FIELDS:
            details = {k: p[k] for k in _EVIDENCE_FIELDS[event.type] if k in p}
            if event.type == "institutional_revision_imported":
                m = p["metadata"]
                label = f"{m['source_id']} · {m['record_id']} · {m['revision']}"
            elif p.get("source"):
                label = p["source"]
            elif event.type in DECISIONS:
                label = p["text"][:150]
        elif (
            event.type == "run_finished"
            and p["values"]
            and (event.session_id, p["run_id"]) in observed_runs
        ):
            details = {"run_id": p["run_id"], "values": p["values"]}
            label = "Measurement · " + ", ".join(v["name"] for v in p["values"])[:150]
        elif event.type == "tool_call_finished" and (event.session_id, p["call_id"]) in retrieval:
            receipt = ev.ToolCallFinished.model_validate(p)
            if receipt.result.is_error or not (body := receipt.result.text().strip()):
                continue
            details = {
                "tool": receipt.tool,
                "call_id": receipt.call_id,
                "excerpt": body[:2000],
                "truncated": len(body) > 2000,
            }
            label = "Source · " + receipt.tool
        elif (
            event.type in ("literature_finished", "subtask_finished")
            and p.get("outcome") == "completed"
            and p.get("sources")
        ):
            details = {"sources": p["sources"]}
            label = "Source excerpts"
        else:
            continue
        rows[event.id] = {
            "id": event.id,
            "type": event.type,
            "label": label,
            "details": details,
            "session_id": event.session_id,
        }
    return rows


def records(events: list[ev.Event], at_cutoff: Callable[[str], dict[str, dict]]) -> list[dict]:
    items: dict[str, list[dict]] = {}
    for event in events:
        if event.type != ev.HypothesisRankingRecorded.event_type:
            continue
        p = ev.HypothesisRankingRecorded.model_validate(event.payload)
        edit = p.edit
        sources = at_cutoff(edit.cutoff)
        ids = edit.cited() | set(edit.revealed)
        if edit.decision_revision:
            ids.add(edit.decision_revision)
        items.setdefault(p.hypothesis_id, []).append(
            {
                **edit.model_dump(mode="json"),
                "id": event.id,
                "round": p.round,
                "evidence": [sources[k] for k in sorted(ids)],
                "time": event.ts.isoformat(),
            }
        )
    return [{"id": k, "history": h} for k, h in items.items()]
