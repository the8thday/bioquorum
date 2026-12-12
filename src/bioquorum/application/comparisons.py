"""Read a frozen method comparison and resolve every measurement from its own run."""

from __future__ import annotations

from collections import Counter
from typing import Any

from bioquorum.core import events as ev
from bioquorum.core.comparison import ComparisonSpec, variant_code
from bioquorum.core.hashing import code_hash
from bioquorum.core.refs import QuoteRef, ValueRef
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.review.binding import render
from bioquorum.review.evidence import DeclaredValue, Evidence
from bioquorum.storage.events import EventStore
from bioquorum.storage.hypotheses import child_history_before


def _arm_row(
    store: EventStore,
    plan: ev.ComparisonPlanned,
    arm: int,
    opening: ev.Event | None,
    closing: ev.Event | None,
    *,
    history: list[ev.Event] | None = None,
) -> dict:
    spec, source = plan.spec, plan.source
    variant = spec.variants[arm - 1] if arm else None
    row: dict[str, Any] = dict(
        arm=arm,
        label=variant.label if variant else "Baseline",
        status="pending",
        reason="",
        session_id=None,
        run_id=None,
        value=None,
        unit=None,
        elapsed_s=None,
        code=None,
        environment=None,
        inputs=[],
        input_paths=[],
        values=[],
        attempt_id=None,
        code_hash=None,
        env_lock_hash=None,
        isolation=None,
        decision=None,
        execution_runs=0,
    )
    if not opening:
        return row
    started = ev.ComparisonArmStarted.model_validate(opening.payload)
    row.update(status="running", session_id=started.session_id, attempt_id=started.attempt_id)
    if closing and history is None:
        history = child_history_before(store.db, started.session_id, closing.id)
    if history is None:
        history = store.read(
            started.session_id,
            types=(
                "tool_call_requested",
                "run_started",
                "run_finished",
                "run_failed",
                "run_cancelled",
                "run_timed_out",
            ),
        )
    requests = {
        event.id
        for event in history
        if event.type == "tool_call_requested"
        and event.causation_id == opening.id
        and event.payload["tool"] == "compare_method_arm"
    }
    runs = {
        p.run_id: p
        for event in history
        if event.type == "run_started"
        and event.causation_id in requests
        and isinstance(p := event.parsed(), ev.RunStarted)
    }
    row["execution_runs"] = len(runs)
    if not closing:
        return row
    finished = ev.ComparisonArmFinished.model_validate(closing.payload)
    row["elapsed_s"] = finished.elapsed_s
    failure = next(
        (
            event.parsed()
            for event in reversed(history)
            if event.type in ("run_failed", "run_timed_out", "run_cancelled")
            and event.payload["run_id"] in runs
        ),
        None,
    )
    rid = (
        failure.run_id
        if isinstance(failure, ev.RunFailed | ev.RunTimedOut | ev.RunCancelled)
        else finished.run_id
    )
    run = runs.get(rid) if rid else None
    row["run_id"] = rid if run else None
    if run:
        row.update(
            {
                key: getattr(run, key)
                for key in (
                    "code",
                    "environment",
                    "code_hash",
                    "input_paths",
                    "env_lock_hash",
                    "isolation",
                    "language",
                    "env_lock_kind",
                )
            }
        )
        row["inputs"] = [v.model_dump(mode="json") for v in run.inputs]
    if finished.error:
        reason = finished.error
        if isinstance(failure, ev.RunFailed):
            reason = failure.error
        elif isinstance(failure, ev.RunTimedOut):
            reason = f"The kernel timed out after {failure.timeout_s:g} seconds."
        elif isinstance(failure, ev.RunCancelled):
            reason = "The kernel run was cancelled."
        row.update(status="failed", reason=reason)
        return row
    terminal = next(
        (
            p
            for e in history
            if e.type == "run_finished"
            and isinstance(p := e.parsed(), ev.RunFinished)
            and p.run_id == rid
        ),
        None,
    )
    row["status"] = "unavailable"
    if run is None or not isinstance(terminal, ev.RunFinished):
        row["reason"] = "The selected run has no completed measurement."
        return row
    row["values"] = [v.model_dump(mode="json") for v in terminal.values]
    try:
        expected = variant_code(source.code, source.language, variant) if variant else source.code
    except ValueError:
        # A plan accepted by an older reader must remain inspectable, including
        # its original run and denominator, without endorsing an ambiguous edit.
        row.update(status="uninformative", reason="The parameter change cannot be verified.")
        return row
    if (
        run.synthetic
        or run.isolation not in ("seatbelt", "bwrap")
        or not run.environment
        or (source.isolation in ("bwrap", "bwrap+net") and run.isolation != "bwrap")
        or (source.isolation == "seatbelt" and run.isolation != "seatbelt")
        or run.language != source.language
        or run.code != expected
        or code_hash(run.code) != run.code_hash
        or run.environment != source.environment
        or run.env_lock_hash != source.env_lock_hash
        or (
            source.env_lock_kind not in (None, "unknown")
            and run.env_lock_kind != source.env_lock_kind
        )
        or run.input_paths != source.input_paths
        or run.inputs != source.inputs
    ):
        row["reason"] = "The run does not match the frozen code, inputs or environment."
        return row
    value = next((v for v in terminal.values if v.name == spec.metric), None)
    if value is None or isinstance(value.value, str) or value.unit != spec.unit:
        row["reason"] = "The agreed numeric measurement or unit is unavailable."
        return row
    row.update(
        status="baseline" if arm == 0 else "measured",
        value=value.value,
        unit=value.unit,
        decision=spec.decision(value.value),
    )
    return row


def frozen_arm_evidence(
    store: EventStore, events: list[ev.Event], sources: dict[str, dict]
) -> dict[str, tuple[ev.Event, set[str]]]:
    """Enrich evidence and identify the exact child measurements public at arm closure."""
    results: dict[str, tuple[ev.Event, set[str]]] = {}
    plans: dict[
        tuple[str | None, str], tuple[ev.ComparisonPlanned, ev.Event, int | float | None]
    ] = {}
    openings: dict[tuple[str | None, str, int], ev.Event] = {}
    baseline: dict[tuple[str | None, str], dict] = {}
    values: dict[tuple[str, str], int | float] = {}
    for event in events:
        payload = event.payload
        if event.type == "run_finished":
            for item in payload["values"]:
                if type(item["value"]) in (int, float):
                    values[(payload["run_id"], item["name"])] = item["value"]
        elif event.type == "comparison_planned":
            plan = ev.ComparisonPlanned.model_validate(payload)
            plans[event.session_id, plan.comparison_id] = (
                plan,
                event,
                values.get((plan.spec.run_id, plan.spec.metric)),
            )
        elif event.type == "comparison_arm_started":
            openings[event.session_id, payload["comparison_id"], payload["arm"]] = event
        elif event.type == "comparison_arm_finished" and event.id in sources:
            finished = ev.ComparisonArmFinished.model_validate(payload)
            key = event.session_id, finished.comparison_id
            info = plans.get(key)
            opening = openings.get((*key, finished.arm))
            details = sources[event.id]["details"]
            if not info or not opening or opening.payload["attempt_id"] != finished.attempt_id:
                details.update(
                    status="unavailable", reason="The frozen plan or child session is missing."
                )
                continue
            plan, planned, original = info
            child = opening.payload["session_id"]
            prefix = child_history_before(store.db, child, event.id)
            row = _arm_row(store, plan, finished.arm, opening, event, history=prefix)
            if original is not None:
                rows: list[dict] = [
                    {"status": "unavailable"} for _ in range(len(plan.spec.variants) + 1)
                ]
                rows[0] = dict(baseline.get(key, rows[0]))
                rows[finished.arm] = row
                _interpret(plan.spec, rows, original)
            elif row["status"] in ("measured", "baseline"):
                row.update(
                    status="unavailable",
                    reason="The original measurement was outside the frozen evidence window.",
                )
            details.update(
                plan_event_id=planned.id,
                run_session_id=child,
                metric=plan.spec.metric,
                label=row["label"],
                status=row["status"],
                reason=row["reason"],
                value=row["value"],
                unit=row["unit"],
            )
            terminal = next(
                (
                    e
                    for e in prefix
                    if e.type == "run_finished" and e.payload["run_id"] == row["run_id"]
                ),
                None,
            )
            if terminal and row["value"] is not None:
                details["run_event_id"] = terminal.id
                variants = plan.spec.variants
                if finished.arm:
                    variants = [variants[finished.arm - 1]]
                names = {plan.spec.metric}
                names.update(v.discriminator for v in variants if v.discriminator)
                results[terminal.id] = terminal, names
                if finished.arm and baseline.get(key, {}).get("run_event_id"):
                    details["baseline_run_event_id"] = baseline[key]["run_event_id"]
            if finished.arm == 0:
                baseline[key] = {**row, "run_event_id": details.get("run_event_id")}
    return results


def _interpret(spec: ComparisonSpec, rows: list[dict], original: int | float) -> None:
    base = rows[0]
    if base["status"] == "baseline" and base["decision"] != spec.decision(original):
        base.update(
            status="unavailable", reason="The new baseline changes the original threshold decision."
        )
    elif base["status"] == "baseline" and base["value"] != original:
        base["reason"] = (
            "The fresh baseline differs from the original measurement but retains its threshold decision."
        )
    for row, variant in zip(rows[1:], spec.variants, strict=True):
        if row["status"] != "measured":
            continue
        if base["status"] != "baseline":
            row.update(status="unavailable", reason="An interpretable fresh baseline is required.")
        elif row["isolation"] != base["isolation"]:
            row.update(
                status="unavailable", reason="The arm and baseline used different isolation."
            )
        elif row["decision"] != base["decision"]:
            row.update(
                status="changed", reason="The variant changes the frozen threshold decision."
            )
        elif variant.discriminator:
            before = next((v for v in base["values"] if v["name"] == variant.discriminator), None)
            after = next((v for v in row["values"] if v["name"] == variant.discriminator), None)
            if not before or not after or before["unit"] != after["unit"]:
                row.update(
                    status="unavailable",
                    reason="The agreed discriminator is missing or its unit differs.",
                )
            elif before["value"] == after["value"]:
                row.update(status="uninformative", reason="The agreed discriminator is unchanged.")
            else:
                row.update(
                    status="stable", reason="The discriminator changed and the decision held."
                )
        elif row["value"] == base["value"]:
            row.update(
                status="uninformative",
                reason="The measurement is unchanged and no discriminator was specified.",
            )
        else:
            row.update(
                status="stable", reason="The decision held for this tested parameter change."
            )


def claim_evidence(history: list[ev.Event], claim: ev.ClaimExtracted) -> Evidence:
    """Use the answer-time source aliases and only the value references this claim earned."""
    prefix = []
    wanted = {(ref.run_id, ref.name) for ref in claim.refs if isinstance(ref, ValueRef)}
    evidence = Evidence()
    for event in history:
        if event.id == claim.source_event_id or (
            event.type == "claim_extracted" and event.payload["claim_id"] == claim.claim_id
        ):
            break
        prefix.append(event)
        if event.type == "run_finished" and isinstance(p := event.parsed(), ev.RunFinished):
            for v in p.values:
                if (p.run_id, v.name) in wanted:
                    evidence.values[v.name] = DeclaredValue(v, p.run_id)
    quotes = {ref.call_id for ref in claim.refs if isinstance(ref, QuoteRef)}
    if quotes:
        evidence.sources = [
            source for source in Evidence.from_events(prefix).sources if source.call_id in quotes
        ]
    return evidence


def _record(store: EventStore, sid: str, history: list[ev.Event], event: ev.Event) -> dict:
    plan = event.parsed()
    assert isinstance(plan, ev.ComparisonPlanned)
    spec = plan.spec
    sources: dict[str, tuple[str | None, ev.RunStarted]] = {}
    original = None
    claim = None
    related: set[str] = set()
    prior: list[str] = []
    starts: dict[int, ev.Event] = {}
    ends: dict[int, ev.Event] = {}
    for item in history:
        if item.type not in (
            "run_started",
            "run_finished",
            "claim_extracted",
            "comparison_planned",
            "comparison_arm_started",
            "comparison_arm_finished",
        ):
            continue
        p = item.parsed()
        if isinstance(p, ev.RunStarted):
            sources[p.run_id] = (item.session_id, p)
        elif isinstance(p, ev.RunFinished) and p.run_id == spec.run_id:
            original = next((v for v in p.values if v.name == spec.metric), None)
        elif isinstance(p, ev.ClaimExtracted) and p.claim_id == spec.claim_id:
            claim = p
        elif (
            isinstance(p, ev.ComparisonPlanned)
            and item.seq < event.seq
            and (p.spec.run_id, p.spec.metric) == (spec.run_id, spec.metric)
        ):
            related.add(p.comparison_id)
        elif isinstance(p, ev.ComparisonArmStarted) and p.comparison_id == plan.comparison_id:
            starts[p.arm] = item
        elif isinstance(p, ev.ComparisonArmFinished):
            if p.comparison_id == plan.comparison_id:
                ends[p.arm] = item
            elif (
                item.seq < event.seq and p.comparison_id in related and p.comparison_id not in prior
            ):
                prior.append(p.comparison_id)
    if not claim or not original or isinstance(original.value, str) or spec.run_id not in sources:
        raise ValueError("The original comparison evidence is incomplete")
    rows = [
        _arm_row(store, plan, i, starts.get(i), ends.get(i)) for i in range(1 + len(spec.variants))
    ]
    _interpret(spec, rows, original.value)
    counts = Counter(row["status"] for row in rows[1:])
    summary = {
        status: counts[status]
        for status in (
            "stable",
            "changed",
            "uninformative",
            "failed",
            "pending",
            "running",
            "unavailable",
        )
    }
    durations = [e.payload.get("elapsed_s") for e in ends.values()]
    unknown = durations.count(None)
    known = sum(seconds for seconds in durations if seconds is not None)
    result = dict(
        format_version=1,
        comparison_id=plan.comparison_id,
        session_id=sid,
        created_at=event.ts.isoformat(),
        actor=event.actor.value,
        plan_event_id=event.id,
        prior_comparison_results=prior,
        spec=spec.model_dump(mode="json"),
        source=plan.source.model_dump(mode="json"),
        source_session_id=sources[spec.run_id][0],
        source_value=original.value,
        claim_template=claim.text,
        claim_text=render(claim.text, claim_evidence(history, claim)),
        prior_cells=[sources[rid][1].model_dump(mode="json") for rid in plan.prefix_run_ids],
        frozen_inputs={k: v.model_dump(mode="json") for k, v in plan.frozen_inputs.items()},
        rows=rows,
        summary=dict(
            summary,
            planned_variants=len(spec.variants),
            extra_runs=sum(r["execution_runs"] for r in rows),
            elapsed_s=None if unknown else known,
            known_elapsed_s=known,
            unknown_elapsed_arms=unknown,
        ),
    )
    check_recordable_json(result)
    return result


def comparison_records(store: EventStore, sid: str) -> list[dict]:
    plans = store.read(sid, types=("comparison_planned",))
    if not plans:
        return []
    history = store.history(sid)
    return [_record(store, sid, history, e) for e in plans]


def comparison_record(store: EventStore, sid: str, comparison_id: str) -> dict:
    plan = next(
        (
            e
            for e in store.read(sid, types=("comparison_planned",))
            if e.payload["comparison_id"] == comparison_id
        ),
        None,
    )
    if not plan:
        raise LookupError("Comparison not found in this session")
    return _record(store, sid, store.history(sid), plan)
