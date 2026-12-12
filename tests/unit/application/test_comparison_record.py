from dataclasses import replace

import pytest

from bioquorum.application.comparisons import comparison_record
from bioquorum.core import events as ev
from bioquorum.core.comparison import ComparisonSpec
from bioquorum.core.enums import Actor, ClaimKind, PermissionClass
from bioquorum.core.hashing import code_hash
from bioquorum.core.refs import NamedValue, ValueRef
from bioquorum.tools import invoke
from bioquorum.tools.comparisons import plan_comparison_spec

CODE = "cut = 1\nbq.value('metric', cut)"
SPEC = dict(
    claim_id="C",
    run_id="R",
    analysis_unit="donor",
    metric="metric",
    unit="ug",
    baseline_method="donor means",
    direction="above",
    threshold=0,
    author="Researcher",
    origin="backfilled",
    variants=[
        dict(
            label="strict",
            parameter="cut",
            baseline=1,
            alternative=2,
            rationale="Exclude low coverage",
            discriminator="membership",
        )
    ],
    untested=["upper cutoff"],
)


def run(store, sid, rid, code, value, member, cause=None, *, unit: str | None = "ug"):
    for p in (
        ev.RunStarted(
            run_id=rid,
            language="python",
            kernel_id=sid,
            code=code,
            code_hash=code_hash(code),
            environment="env",
            isolation="seatbelt",
        ),
        ev.RunFinished(
            run_id=rid,
            run_key="k",
            values=[
                NamedValue(name="metric", value=value, unit=unit),
                NamedValue(name="membership", value=member),
            ],
        ),
    ):
        store.append(p, session_id=sid, actor=Actor.TOOL, causation_id=cause)


@pytest.fixture
def prepared(ctx):
    ctx.store.append(
        ev.SessionCreated(project_id="P", title="Original"), session_id="S", actor=Actor.USER
    )
    run(ctx.store, "S", "R", CODE, 1, "group-a")
    ctx.store.append(
        ev.ClaimExtracted(
            claim_id="C",
            source_event_id="source",
            text="metric {{metric}} is positive",
            kind=ClaimKind.NUMERIC,
            refs=[ValueRef(run_id="R", name="metric")],
        ),
        session_id="S",
        actor=Actor.SYSTEM,
    )
    return replace(ctx, actor=Actor.USER)


def arm(store, cid, i, code, result, member, error=None, *, unit: str | None = "ug"):
    sid, rid = f"arm{i}", f"run{i}"
    _, opening = store.append_streams(
        [
            (sid, ev.SessionCreated(project_id="P", title=sid)),
            (
                "S",
                ev.ComparisonArmStarted(comparison_id=cid, arm=i, attempt_id=sid, session_id=sid),
            ),
        ],
        actor=Actor.USER,
    )
    request = store.append(
        ev.ToolCallRequested(
            tool="compare_method_arm", call_id=sid, args={}, permission=PermissionClass.EXECUTE
        ),
        session_id=sid,
        actor=Actor.USER,
        causation_id=opening.id,
    )
    if error is None:
        run(store, sid, rid, code, result, member, request.id, unit=unit)
    else:
        store.append(
            ev.RunStarted(run_id=rid, kernel_id=sid, code=code, code_hash=code_hash(code)),
            session_id=sid,
            actor=Actor.TOOL,
            causation_id=request.id,
        )
        store.append(
            ev.RunFailed(run_id=rid, error="No paired donors"), session_id=sid, actor=Actor.TOOL
        )
    store.append(
        ev.ComparisonArmFinished(
            comparison_id=cid,
            arm=i,
            attempt_id=sid,
            run_id=rid if not error else None,
            error=error,
            elapsed_s=1.0,
        ),
        session_id="S",
        actor=Actor.SYSTEM,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("value", "member", "error", "expected"),
    [
        (5, "group-b", None, "stable"),
        (0, "group-b", None, "changed"),
        (5, "group-a", None, "uninformative"),
        (None, None, "No kernel", "failed"),
    ],
)
async def test_readback_uses_actual_runs_and_all_planned_arms(
    prepared, value, member, error, expected
):
    part = await invoke(plan_comparison_spec(), SPEC, prepared)
    assert not part.is_error
    cid = part.text()
    rec = comparison_record(prepared.store, "S", cid)
    assert rec["rows"][1]["status"] == "pending"
    arm(prepared.store, cid, 0, CODE, 1, "group-a")
    arm(prepared.store, cid, 1, CODE.replace("cut = 1", "cut = 2"), value, member, error)
    rec = comparison_record(prepared.store, "S", cid)
    assert rec["rows"][1]["status"] == expected
    assert rec["summary"]["planned_variants"] == 1
    assert rec["summary"][expected] == 1
    assert rec["claim_text"] == "metric 1 is positive"
    if error:
        assert "No paired donors" in rec["rows"][1]["reason"]
        assert rec["rows"][1]["run_id"] == "run1"
    run(prepared.store, "arm1", "unrelated", CODE, 99, "later-cohort")
    assert comparison_record(prepared.store, "S", cid) == rec
    later = await invoke(plan_comparison_spec(), dict(SPEC, origin="prospective"), prepared)
    assert comparison_record(prepared.store, "S", later.text())["prior_comparison_results"] == [cid]


@pytest.mark.anyio
async def test_different_input_binding_unit_or_changed_code_cannot_ground_a_result(prepared):
    for patch in ({"claim_id": "missing"}, {"metric": "other"}, {"unit": "mg"}):
        part = await invoke(plan_comparison_spec(), dict(SPEC, **patch), prepared)
        assert part.is_error
    cid = (await invoke(plan_comparison_spec(), SPEC, prepared)).text()
    arm(prepared.store, cid, 0, CODE, 1, "group-a")
    arm(prepared.store, cid, 1, "cut = 2\n# different computation", 100, "group-b")
    assert comparison_record(prepared.store, "S", cid)["rows"][1]["status"] == "unavailable"
    with pytest.raises(ValueError, match="already"):
        prepared.store.append(
            ev.ComparisonArmStarted(comparison_id=cid, arm=1, attempt_id="dup", session_id="arm1"),
            session_id="S",
            actor=Actor.USER,
        )


@pytest.mark.anyio
async def test_baseline_drift_is_visible_even_when_the_decision_holds(prepared):
    cid = (await invoke(plan_comparison_spec(), SPEC, prepared)).text()
    arm(prepared.store, cid, 0, CODE, 2, "group-a")
    arm(prepared.store, cid, 1, CODE.replace("cut = 1", "cut = 2"), 3, "group-b")
    rec = comparison_record(prepared.store, "S", cid)
    assert rec["rows"][0]["status"] == "baseline"
    assert rec["rows"][0]["reason"] and rec["rows"][0]["value"] != rec["source_value"]
    assert rec["rows"][1]["status"] == "stable"


@pytest.mark.anyio
async def test_missing_original_units_can_be_annotated_without_changing_evidence(prepared):
    code = CODE
    store = prepared.store
    run(store, "S", "unitless", code, 1, "group-a", unit=None)
    store.append(
        ev.ClaimExtracted(
            claim_id="unitless",
            source_event_id="old",
            text="Ratio {{metric}}.",
            kind=ClaimKind.NUMERIC,
            refs=[ValueRef(name="metric", run_id="unitless")],
        ),
        session_id="S",
        actor=Actor.SYSTEM,
    )
    annotation = dict(
        unit_annotation="fraction",
        unit_basis="Recorded code divides the retained count by the total.",
    )
    spec = dict(
        SPEC, claim_id="unitless", run_id="unitless", metric="metric", unit=None, **annotation
    )
    for wrong in (
        dict(spec, unit_basis=None),
        dict(SPEC, **annotation),
        dict(spec, unit="fraction"),
    ):
        assert (await invoke(plan_comparison_spec(), wrong, prepared)).is_error
    result = await invoke(plan_comparison_spec(), spec, prepared)
    assert not result.is_error, result.text()
    record = comparison_record(store, "S", result.text())
    assert record["spec"]["unit"] is None and record["spec"]["unit_annotation"] == "fraction"
    assert record["spec"]["author"] and record["created_at"] and record["spec"]["unit_basis"]
    cid = result.text()
    arm(store, cid, 0, code, 1, "group-a", unit=None)
    arm(store, cid, 1, code.replace("cut = 1", "cut = 2"), 3, "group-b", unit="fraction")
    rows = comparison_record(store, "S", cid)["rows"]
    assert rows[0]["status"] == "baseline" and rows[0]["unit"] is None
    assert rows[1]["status"] == "unavailable" and "unit" in rows[1]["reason"]


@pytest.mark.anyio
async def test_equal_metric_without_discriminator_is_uninformative(prepared):
    spec = ComparisonSpec.model_validate(SPEC).model_dump(mode="json")
    spec["variants"][0].pop("discriminator")
    cid = (await invoke(plan_comparison_spec(), spec, prepared)).text()
    arm(prepared.store, cid, 0, CODE, 1, "group-a")
    arm(prepared.store, cid, 1, CODE.replace("cut = 1", "cut = 2"), 1, "group-a")
    rec = comparison_record(prepared.store, "S", cid)
    assert rec["rows"][1]["status"] == "uninformative"
    assert rec["summary"]["stable"] == 0
    assert rec["summary"]["planned_variants"] == 1


@pytest.mark.anyio
async def test_legacy_rebound_plan_remains_readable_without_evidence_of_stability(prepared):
    from bioquorum.storage.rebuild import rebuild

    code = "cut = 1\nfrom math import pi as cut\nbq.value('metric', cut)"
    store = prepared.store
    run(store, "S", "old", code, 1, "group-a")
    source = store.read("S", types=["run_started"])[-1].parsed()
    assert isinstance(source, ev.RunStarted)
    store.append(
        ev.ClaimExtracted(
            claim_id="old-claim",
            source_event_id="old-answer",
            text="Metric {{metric}}.",
            kind=ClaimKind.NUMERIC,
            refs=[ValueRef(run_id="old", name="metric")],
        ),
        session_id="S",
        actor=Actor.SYSTEM,
    )
    spec = ComparisonSpec.model_validate(dict(SPEC, run_id="old", claim_id="old-claim"))
    assert (await invoke(plan_comparison_spec(), spec.model_dump(mode="json"), prepared)).is_error
    store.append(
        ev.ComparisonPlanned(comparison_id="old-plan", spec=spec, source=source),
        actor=Actor.USER,
        session_id="S",
    )
    arm(store, "old-plan", 0, code, 1, "group-a")
    arm(store, "old-plan", 1, code.replace("cut = 1", "cut = 2"), 1, "group-b")
    rec = comparison_record(store, "S", "old-plan")
    assert rec["rows"][1]["status"] == "uninformative"
    assert rec["rows"][1]["run_id"] == "run1"
    assert rec["summary"]["planned_variants"] == 1
    rebuild(store.db)
    assert comparison_record(store, "S", "old-plan") == rec
