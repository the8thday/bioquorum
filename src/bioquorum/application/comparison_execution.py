"""Execute a frozen method comparison in independent, offline kernel sessions."""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from filelock import AsyncFileLock, Timeout

from bioquorum.application import workspace
from bioquorum.application.comparisons import comparison_record
from bioquorum.application.environment import project_environment, selected_lock_kind
from bioquorum.core import events as ev
from bioquorum.core.comparison import variant_code
from bioquorum.core.enums import Actor, PermissionClass
from bioquorum.core.hashing import code_hash
from bioquorum.core.ids import new_id
from bioquorum.policy.permissions import PermissionRequest
from bioquorum.policy.secrets import redact
from bioquorum.runtime.manager import KernelManager, jupyter_factory
from bioquorum.tools import ToolContext, invoke
from bioquorum.tools.builtin.packages import environment_lock
from bioquorum.tools.replay import (
    NoArguments,
    dependency_chain,
    external_inputs,
    recorded_writes,
    replay_cells,
)
from bioquorum.tools.spec import ToolResult, ToolSpec

if TYPE_CHECKING:
    from bioquorum.application.controls import ResearchControls


async def _run(
    controls: ResearchControls,
    history: list[ev.Event],
    plan: ev.ComparisonPlanned,
    start: ev.ComparisonArmStarted,
    ctx: ToolContext,
    attempted: dict[str, str],
) -> ToolResult:
    ws = controls.ws
    chain = dependency_chain(history, plan.source)
    writes = recorded_writes(history)
    inputs = external_inputs(chain, writes)
    if (
        chain[-1] != plan.source
        or [cell.run_id for cell in chain[:-1]] != plan.prefix_run_ids
        or inputs != plan.frozen_inputs
    ):
        raise ValueError("The source cells or input versions differ from the frozen comparison")
    python, lock = project_environment(
        ws.root, use_pixi=bool(ws.config.get("kernel", {}).get("pixi"))
    )
    kind = selected_lock_kind(ws.root, python, lock)
    for cell in chain:
        if (
            cell.synthetic
            or cell.language not in ("python", "r")
            or cell.code_hash != code_hash(cell.code)
        ):
            raise ValueError("The source calculation needs intact, recorded Python or R code")
        if (
            not cell.environment
            or cell.env_lock_hash != lock
            or cell.env_lock_kind not in (None, "unknown", kind)
        ):
            raise ValueError("The source environment or its lock is unavailable")
        if cell.language != plan.source.language and (
            ctx.permissions.lookup(
                PermissionRequest(
                    PermissionClass.EXECUTE, cell.language, start.session_id, ws.project_id
                )
            )
            is None
        ):
            raise ValueError(f"Project permission to execute {cell.language} was not granted")
    for name in inputs:
        request = PermissionRequest(
            PermissionClass.READ_FS,
            str((ws.root / name).resolve()),
            start.session_id,
            ws.project_id,
        )
        if ctx.permissions.lookup(request) is None:
            raise ValueError("Project permission to read a declared input was not granted")
    code = plan.source.code
    if start.arm:
        code = variant_code(code, plan.source.language, plan.spec.variants[start.arm - 1])
    with TemporaryDirectory(prefix="bq-comparison-") as temporary:
        root = Path(temporary).resolve()
        sandbox = replace(
            ws.kernel_sandbox(),
            workdir=root,
            macos=sys.platform == "darwin",
            network=False,
            hidden=(),
            read_only=tuple(root / name for name in inputs),
        )
        manager = KernelManager(
            controls.kernel_factory
            or jupyter_factory(
                root,
                sandbox=sandbox,
                require_isolation=True,
                python_executable=python,
                observe_lineage=True,
            )
        )
        context = replace(
            ctx,
            workdir=root,
            cas=ws.cas(),
            kernels=manager,
            env_lock_hash=lock,
            env_lock_kind=kind,
        )
        try:
            return await replay_cells(context, chain, writes, final_code=code, attempts=attempted)
        finally:
            await manager.shutdown_all()


async def _execute_arm(
    controls: ResearchControls,
    sid: str,
    plan: ev.ComparisonPlanned,
    history: list[ev.Event],
    arm: int,
    cause: str,
) -> None:
    child = new_id()
    start = ev.ComparisonArmStarted(
        comparison_id=plan.comparison_id, arm=arm, attempt_id=new_id(), session_id=child
    )
    title = plan.spec.variants[arm - 1].label if arm else "Baseline"
    _, opening = controls.store.append_streams(
        [
            (
                child,
                ev.SessionCreated(
                    project_id=controls.ws.project_id, title=f"Method comparison · {title}"[:160]
                ),
            ),
            (sid, start),
        ],
        actor=Actor.USER,
        causation_id=cause,
    )
    began = time.monotonic()
    attempted: dict[str, str] = {}

    async def perform(_args: NoArguments, ctx: ToolContext) -> ToolResult:
        return await _run(controls, history, plan, start, ctx, attempted)

    spec = ToolSpec(
        "compare_method_arm",
        "Run a frozen analysis choice.",
        perform,
        permission=PermissionClass.EXECUTE,
        args_model=NoArguments,
        target=lambda *_: plan.source.language,
    )
    error = None
    try:
        context = ToolContext(
            store=controls.store,
            session_id=child,
            actor=Actor.USER,
            permissions=workspace.default_permissions(controls.ws, allow=[], servers=[]),
            workdir=controls.ws.root,
            project_id=controls.ws.project_id,
            classification=controls.ws.classification,
        )
        result = await invoke(spec, {}, context, call_id=start.attempt_id, causation_id=opening.id)
        if result.is_error:
            error = redact(result.text())[:1500] or "Method comparison failed."
    except asyncio.CancelledError:
        error = "Method comparison interrupted."
        raise
    except OSError as exc:
        error = (
            f"A required file or local execution resource was unavailable ({type(exc).__name__})."
        )
    except Exception as exc:
        error = redact(str(exc))[:1500] or "Method comparison failed."
    finally:
        run_id = attempted.get(plan.source.run_id)
        if error and not run_id:
            run_id = _last_started_run(
                controls.store.read(child, types=("tool_call_requested", "run_started")), opening.id
            )
        controls.store.append(
            ev.ComparisonArmFinished(
                comparison_id=start.comparison_id,
                arm=arm,
                attempt_id=start.attempt_id,
                run_id=run_id,
                error=error,
                elapsed_s=time.monotonic() - began,
            ),
            session_id=sid,
            actor=Actor.SYSTEM,
            causation_id=opening.id,
        )


def _last_started_run(child: list[ev.Event], opening_id: str) -> str | None:
    """Find the last attempted cell, including a prefix that failed before the target."""
    calls = {
        entry.id
        for entry in child
        if entry.type == "tool_call_requested"
        and entry.causation_id == opening_id
        and entry.payload["tool"] == "compare_method_arm"
    }
    return next(
        (
            entry.payload["run_id"]
            for entry in reversed(child)
            if entry.type == "run_started" and entry.causation_id in calls
        ),
        None,
    )


async def _recover_arm(controls: ResearchControls, sid: str, event: ev.Event) -> None:
    """Close a run abandoned by a previous process. Its arm stays in the denominator."""
    start = ev.ComparisonArmStarted.model_validate(event.payload)
    child = controls.require_session(start.session_id)
    last_run = _last_started_run(child, event.id)
    await controls._recover_calls(start.session_id, child)
    controls.store.append(
        ev.ComparisonArmFinished(
            comparison_id=start.comparison_id,
            arm=start.arm,
            attempt_id=start.attempt_id,
            run_id=last_run,
            error="The previous process exited before completing this comparison arm.",
            elapsed_s=None,
        ),
        session_id=sid,
        actor=Actor.SYSTEM,
        causation_id=event.id,
    )


async def recover_idle_arm(controls: ResearchControls, sid: str, event: ev.Event) -> None:
    """On startup, reconcile only after acquiring the same lock held by live executors."""
    try:
        async with AsyncFileLock(controls.ws.state_dir / "comparisons.lock", timeout=0):
            closed = controls.store.read(
                sid, from_seq=event.seq + 1, types=("comparison_arm_finished",)
            )
            if not any(
                item.payload["attempt_id"] == event.payload["attempt_id"] for item in closed
            ):
                await _recover_arm(controls, sid, event)
    except Timeout:
        return


async def execute(controls: ResearchControls, sid: str, comparison_id: str) -> dict:
    """Run each still-unstarted arm once, under the current project and environment policy."""
    controls.require_active_session(sid)
    if controls.demo:
        raise ValueError("Open a research project to run a method comparison")
    async with (
        AsyncFileLock(controls.ws.state_dir / "comparisons.lock"),
        environment_lock(controls.ws.root).read_lock(),
    ):
        controls.ensure_idle()
        events = controls.require_active_session(sid)
        opening = next(
            (
                e
                for e in events
                if e.type == "comparison_planned" and e.payload["comparison_id"] == comparison_id
            ),
            None,
        )
        if opening is None:
            raise LookupError("Comparison not found in this session")
        plan = ev.ComparisonPlanned.model_validate(opening.payload)
        started = {
            e.payload["arm"]: e
            for e in events
            if e.type == "comparison_arm_started" and e.payload["comparison_id"] == comparison_id
        }
        finished = {
            e.payload["arm"]
            for e in events
            if e.type == "comparison_arm_finished" and e.payload["comparison_id"] == comparison_id
        }
        controls.reviewing = True
        try:
            history = controls.store.history(sid, to_seq=opening.seq)
            for arm in range(len(plan.spec.variants) + 1):
                if arm in finished:
                    continue
                if arm in started:
                    await _recover_arm(controls, sid, started[arm])
                else:
                    await _execute_arm(controls, sid, plan, history, arm, opening.id)
        finally:
            controls.reviewing = False
    return comparison_record(controls.store, sid, comparison_id)
