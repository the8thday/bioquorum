"""Fresh-kernel comparisons preserve input bytes, failed arms and the original evidence."""

import asyncio

import pytest

from bioquorum.application import comparison_execution, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core import events as ev
from bioquorum.core.comparison import ComparisonSpec
from bioquorum.core.enums import Actor, ClaimKind, Classification, PermissionClass
from bioquorum.core.hashing import code_hash, run_key
from bioquorum.core.ids import new_id
from bioquorum.core.messages import Message
from bioquorum.core.refs import NamedValue, ValueRef
from bioquorum.runtime import FakeKernel, Script
from bioquorum.runtime.values import value_output

pytestmark = pytest.mark.anyio


class KernelFixture(FakeKernel):
    environment = "fixture-fingerprint"
    synthetic = False

    @property
    def isolation(self) -> str:
        return "bwrap"


def setup_study(tmp_path, *, source_isolation="bwrap"):
    kernels = []

    async def factory(_language):
        kernel = KernelFixture()
        kernel.on("cut = 2", Script.fail("ValueError", "no samples"))
        kernel.on("cut =", Script(outputs=[value_output("n", 3, unit="records")]))
        kernels.append(kernel)
        return kernel

    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    controls = ResearchControls(ws, kernel_factory=factory)
    sid = controls.new_session("Original evidence")
    ref = ws.cas().put_bytes(b"frozen input")
    source = ev.RunStarted(
        run_id=new_id(),
        kernel_id=new_id(),
        inputs=[ref],
        input_paths=["data.txt"],
        code="cut = 1\nbq.value('n', n - cut, unit='records')",
        code_hash=code_hash("cut = 1\nbq.value('n', n - cut, unit='records')"),
        environment="fixture-fingerprint",
        isolation=source_isolation,
    )
    prefix = source.model_copy(
        update={"run_id": new_id(), "code": "n = 4", "code_hash": code_hash("n = 4")}
    )
    count = NamedValue(name="n", value=3, unit="records")
    for cell in (prefix, source):
        controls.store.append_chain(
            [
                cell,
                ev.RunFinished(
                    run_id=cell.run_id,
                    run_key=run_key(cell.code_hash, None, [ref.content_hash]),
                    values=[count] if cell == source else [],
                ),
            ],
            actor=Actor.TOOL,
            session_id=sid,
        )
    answer = controls.store.append(
        ev.AssistantMessage(message=Message.assistant("{{n}}")), session_id=sid, actor=Actor.AGENT
    )
    claim_id = new_id()
    controls.store.append(
        ev.ClaimExtracted(
            claim_id=claim_id,
            source_event_id=answer.id,
            text="{{n}}",
            kind=ClaimKind.NUMERIC,
            refs=[ValueRef(run_id=source.run_id, name="n")],
        ),
        session_id=sid,
        actor=Actor.REVIEWER,
    )
    plan = ev.ComparisonPlanned(
        comparison_id=new_id(),
        source=source,
        prefix_run_ids=[prefix.run_id],
        frozen_inputs={"data.txt": ref},
        spec=ComparisonSpec.model_validate(
            dict(
                claim_id=claim_id,
                run_id=source.run_id,
                metric="n",
                unit="records",
                analysis_unit="record",
                baseline_method="threshold",
                direction="above",
                threshold=0,
                author="analyst",
                origin="prospective",
                variants=[
                    dict(
                        label="alternate",
                        parameter="cut",
                        baseline=1,
                        alternative=2,
                        rationale="alternate threshold",
                    )
                ],
            )
        ),
    )
    controls.store.append(plan, session_id=sid, actor=Actor.USER)
    return controls, sid, plan, kernels


async def test_each_arm_uses_a_fresh_kernel_and_separate_stream(tmp_path):
    c, sid, plan, kernels = setup_study(tmp_path)
    (tmp_path / "data.txt").write_text("not the preserved version")
    await comparison_execution.execute(c, sid, plan.comparison_id)
    assert [k.executed for k in kernels] == [
        ["n = 4", plan.source.code],
        ["n = 4", plan.source.code.replace("cut = 1", "cut = 2")],
    ]
    assert all(k.closed for k in kernels)
    starts = [e.payload for e in c.store.read(sid, types=["comparison_arm_started"])]
    ends = [e.payload for e in c.store.read(sid, types=["comparison_arm_finished"])]
    assert len({s["session_id"] for s in starts}) == 2
    assert not ends[0]["error"] and "no samples" in ends[1]["error"] and ends[1]["run_id"]
    assert all(e["elapsed_s"] > 0 for e in ends)
    for row, end in zip(starts, ends, strict=True):
        child = c.store.read(row["session_id"])
        assert any(
            e.type == "run_started"
            and e.payload["run_id"] == end["run_id"]
            and e.payload["inputs"] == plan.source.model_dump(mode="json")["inputs"]
            for e in child
        )
        assert any(e.type == "tool_call_requested" for e in child)
    assert len(c.store.read(sid, types=["run_started"])) == 2
    await comparison_execution.execute(c, sid, plan.comparison_id)
    assert len(kernels) == 2


@pytest.mark.parametrize("failure", ["cas", "permission"])
async def test_preflight_failure_is_retained_for_every_arm(tmp_path, failure):
    c, sid, plan, kernels = setup_study(tmp_path)
    if failure == "cas":
        c.ws.cas().path(plan.source.inputs[0].content_hash).write_text("damaged")
    else:
        c.ws.config["permissions"] = {"revoked": [["execute", "python"]]}
    await comparison_execution.execute(c, sid, plan.comparison_id)
    assert not kernels
    ends = c.store.read(sid, types=["comparison_arm_finished"])
    assert len(ends) == 2 and all(e.payload["error"] for e in ends)


async def test_concurrent_clients_do_not_duplicate_an_arm(tmp_path):
    c, sid, plan, kernels = setup_study(tmp_path)
    other = ResearchControls(c.ws, kernel_factory=c.kernel_factory)
    await asyncio.gather(
        comparison_execution.execute(c, sid, plan.comparison_id),
        comparison_execution.execute(other, sid, plan.comparison_id),
    )
    assert len(kernels) == 2
    assert len(c.store.read(sid, types=["comparison_arm_finished"])) == 2


async def test_restart_closes_the_reserved_arm_and_continues_remaining_arms(tmp_path):
    c, sid, plan, kernels = setup_study(tmp_path)
    child = new_id()
    c.store.append_streams(
        [
            (child, ev.SessionCreated(project_id=c.ws.project_id, title="Interrupted arm")),
            (
                sid,
                ev.ComparisonArmStarted(
                    comparison_id=plan.comparison_id, arm=0, attempt_id=new_id(), session_id=child
                ),
            ),
        ],
        actor=Actor.USER,
    )
    before = ev.ToolCallRequested(
        call_id=new_id(), tool="compare_method_arm", args={}, permission=PermissionClass.EXECUTE
    )
    opening = c.store.read(sid, types=["comparison_arm_started"])[0]
    call = c.store.append(before, session_id=child, actor=Actor.USER, causation_id=opening.id)
    partial_id = new_id()
    c.store.append(
        plan.source.model_copy(update={"run_id": partial_id, "kernel_id": new_id()}),
        session_id=child,
        actor=Actor.TOOL,
        causation_id=call.id,
    )
    await c.recover_verification()
    assert c.store.read(child, types=["tool_call_failed"])[0].payload["call_id"] == before.call_id
    await comparison_execution.execute(c, sid, plan.comparison_id)
    ends = c.store.read(sid, types=["comparison_arm_finished"])
    assert len(ends) == 2 and "exited" in ends[0].payload["error"]
    assert ends[0].payload["run_id"] == partial_id and ends[0].payload["elapsed_s"] is None
    assert c.store.read(child, types=["run_cancelled"])[0].payload["run_id"] == partial_id
    assert len(kernels) == 1


async def test_legacy_public_source_gets_offline_seatbelt_without_project_opt_in(
    tmp_path, monkeypatch
):
    c, sid, plan, _ = setup_study(tmp_path, source_isolation="none")
    c.kernel_factory = None
    sandboxes = []

    class MacKernel(KernelFixture):
        @property
        def isolation(self) -> str:
            return "seatbelt"

    def fresh_factory(_root, *, sandbox, require_isolation, **_):
        sandboxes.append(sandbox)
        assert require_isolation and sandbox.macos and not sandbox.network

        async def make(_language):
            kernel = MacKernel()
            kernel.on("cut =", Script(outputs=[value_output("n", 3, unit="records")]))
            return kernel

        return make

    monkeypatch.setattr(comparison_execution.sys, "platform", "darwin")
    monkeypatch.setattr(comparison_execution, "jupyter_factory", fresh_factory)
    await comparison_execution.execute(c, sid, plan.comparison_id)
    assert len(sandboxes) == 2
    assert all(not e.payload["error"] for e in c.store.read(sid, types=["comparison_arm_finished"]))


async def test_startup_recovery_preserves_an_arm_running_in_another_controller(tmp_path):
    c, sid, plan, _ = setup_study(tmp_path)
    began = asyncio.Event()
    proceed = asyncio.Event()
    old_factory = c.kernel_factory
    assert old_factory is not None

    async def paused_factory(language):
        began.set()
        await proceed.wait()
        return await old_factory(language)

    c.kernel_factory = paused_factory
    running = asyncio.create_task(comparison_execution.execute(c, sid, plan.comparison_id))
    try:
        await asyncio.wait_for(began.wait(), timeout=5)
        await asyncio.wait_for(ResearchControls(c.ws).recover_verification(), timeout=5)
        assert not c.store.read(sid, types=["comparison_arm_finished"])
    finally:
        proceed.set()
        await running


async def test_failed_prerequisite_links_to_the_actual_run_and_reason(tmp_path):
    c, sid, plan, _ = setup_study(tmp_path)

    async def factory(_language):
        return KernelFixture().on("n = 4", Script.fail("ValueError", "missing setup"))

    c.kernel_factory = factory
    record = await comparison_execution.execute(c, sid, plan.comparison_id)
    for row in record["rows"]:
        assert row["status"] == "failed" and "missing setup" in row["reason"]
        assert row["run_id"] and row["code"] == "n = 4" and row["value"] is None


async def test_result_arriving_after_arm_closure_is_not_comparison_evidence(tmp_path):
    from bioquorum.application import hypotheses, program_record, programs
    from bioquorum.application.comparisons import comparison_record

    c, sid, plan, _ = setup_study(tmp_path)
    pid = (await programs.create(c, "Frozen comparison"))["id"]
    await programs.attach(c, pid, sid)
    child, attempt, rid = new_id(), new_id(), new_id()
    _, opening = c.store.append_streams(
        [
            (child, ev.SessionCreated(project_id=c.ws.project_id, title="Late output")),
            (
                sid,
                ev.ComparisonArmStarted(
                    comparison_id=plan.comparison_id, arm=0, attempt_id=attempt, session_id=child
                ),
            ),
        ],
        actor=Actor.USER,
    )
    request = c.store.append(
        ev.ToolCallRequested(
            call_id=attempt, tool="compare_method_arm", args={}, permission=PermissionClass.EXECUTE
        ),
        session_id=child,
        actor=Actor.USER,
        causation_id=opening.id,
    )
    c.store.append(
        plan.source.model_copy(update={"run_id": rid, "kernel_id": new_id()}),
        session_id=child,
        actor=Actor.TOOL,
        causation_id=request.id,
    )
    closed = c.store.append(
        ev.ComparisonArmFinished(
            comparison_id=plan.comparison_id, arm=0, attempt_id=attempt, run_id=rid
        ),
        session_id=sid,
        actor=Actor.SYSTEM,
        causation_id=opening.id,
    )
    before = comparison_record(c.store, sid, plan.comparison_id)
    assert before["rows"][0]["status"] == "unavailable"
    late = c.store.append(
        ev.RunFinished(
            run_id=rid, run_key="late", values=[NamedValue(name="n", value=99, unit="records")]
        ),
        session_id=child,
        actor=Actor.TOOL,
        causation_id=request.id,
    )
    index = hypotheses.index(c, pid)
    evidence = next(e for e in index["evidence"] if e["id"] == closed.id)
    assert evidence["details"]["status"] == "unavailable"
    assert "run_event_id" not in evidence["details"]
    with pytest.raises(LookupError):
        program_record.record(c, pid, late.id)
    assert comparison_record(c.store, sid, plan.comparison_id) == before
