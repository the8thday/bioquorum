"""Minimal agent loop (ARCHITECTURE.md §6.6).

user_message -> [model call -> assistant_message -> tool calls via invoke()]* -> answer.
Every step is driven by events: the context is rebuilt from the log each turn. The loop
never touches runtime, connectors or MCP directly (ADR-006, enforced by import-linter).

Mechanisms with their own switches (ADR-018):
- ``binding``: the evidence-binding prompt and ``[source sN]`` labels (ADR-014).
- ``binding_retries``: rounds in which unresolved bindings go back to the model (max 2, §6.5).
"""

from __future__ import annotations

import ast
import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from bioquorum.agent.budget import Budget, BudgetMeter
from bioquorum.agent.compaction import compact_history
from bioquorum.agent.context import conversation
from bioquorum.agent.prompts import binding_feedback, worker_system
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, ModelRole, PermissionClass
from bioquorum.core.messages import Message, ToolCallPart, ToolResultPart
from bioquorum.models.client import ModelClient, OnDelta
from bioquorum.models.config import ConfigError
from bioquorum.policy.secrets import recorded_args, recorded_message
from bioquorum.review.binding import unresolved
from bioquorum.review.evidence import Evidence
from bioquorum.tools.context import ToolContext
from bioquorum.tools.invoke import invoke_by_name, refuse_pending
from bioquorum.tools.registry import ToolRegistry

DEFAULT_MAX_STEPS = 12
MAX_BINDING_RETRIES = 2  # the per-finding round-trip cap of ARCHITECTURE.md §6.5

OnToolCall = Callable[[ToolCallPart], Awaitable[None] | None]
OnToolResult = Callable[[ToolCallPart, ToolResultPart], Awaitable[None] | None]


@dataclass
class Hooks:
    """Optional callbacks for a UI (the CLI prints progress). They observe; they decide nothing."""

    on_tool_call: OnToolCall | None = None
    on_tool_result: OnToolResult | None = None
    on_model_delta: OnDelta | None = None


@dataclass
class TurnResult:
    answer: Message
    answer_event_id: str
    steps: int
    tool_calls: int = 0
    stopped_early: bool = False
    model_specs: list[str] = field(default_factory=list)
    binding_retries: int = 0
    stop_reason: str | None = None


def _restores_literals(name: str, args: dict) -> bool:
    """Only restore simple bindings. An empty output list does not prove a cell is pure."""
    code = args.get("code")
    if args.get("output_files") or not isinstance(code, str):
        return False
    if name == "r_execute":
        return all(
            re.fullmatch(
                r"[A-Za-z][A-Za-z0-9._]*\s*(?:<-|=)\s*"
                r"(?:TRUE|FALSE|NULL|[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)",
                line.strip(),
            )
            for line in code.splitlines()
            if line.strip()
        )
    try:
        tree = ast.parse(code)
    except (ValueError, SyntaxError, RecursionError):
        return False
    literals = (
        ast.Constant,
        ast.Tuple,
        ast.List,
        ast.Dict,
        ast.Set,
        ast.Load,
        ast.UnaryOp,
        ast.UAdd,
        ast.USub,
    )
    return all(
        isinstance(stmt, ast.Assign)
        and all(isinstance(target, ast.Name) for target in stmt.targets)
        and all(isinstance(node, literals) for node in ast.walk(stmt.value))
        for stmt in tree.body
    )


def _resume_key(name: str, args: dict) -> tuple[str, dict]:
    # The same cell can write again even if the model changes its timeout or declarations.
    if name in ("python_execute", "r_execute"):
        return name, {"code": args.get("code")}
    return name, args


def _repeatable_on_resume(registry: ToolRegistry, name: str, args: dict) -> bool:
    """Only pure reads and limited in-memory setup can repeat after interruption."""
    if name in ("python_execute", "r_execute"):
        return _restores_literals(name, args)
    if name == "research_coverage" and args.get("action") == "inspect":
        return True
    spec = registry.get(name) if name in registry else None
    return spec is not None and (spec.permission is PermissionClass.READ_FS or spec.parallel_read)


def _resume_refusal(
    registry: ToolRegistry,
    call: ToolCallPart,
    logged_args: dict,
    previous: dict[str, tuple[str, dict]],
    receipts: dict[str, str],
) -> str | None:
    key = _resume_key(call.name, logged_args)
    last = next((i for i in reversed(previous) if previous[i] == key), None)
    if last is None or _repeatable_on_resume(registry, call.name, call.args):
        return None
    reason = "This operation already entered execution before the interruption."
    if receipt := receipts.get(last):
        return f"{reason} Use its recorded result (event {receipt})."
    return f"{reason} No successful result is recorded. Verify the outcome before retrying."


async def _call(hook, *args) -> None:
    if hook is not None:
        r = hook(*args)
        if r is not None:
            await r


async def run_turn(
    question: str,
    *,
    client: ModelClient,
    registry: ToolRegistry,
    ctx: ToolContext,
    max_steps: int | None = None,
    hooks: Hooks | None = None,
    system: str | None = None,
    binding: bool = True,
    binding_retries: int = 0,
    budget: Budget | None = None,
    budget_meter: BudgetMeter | None = None,
    resume_events: list[ev.Event] | None = None,
    before_first_model: Callable[[ev.Event], Awaitable[None]] | None = None,
    references: bool = False,
    compact_at_bytes: int | None = None,
) -> TurnResult:
    hooks = hooks or Hooks()
    system = system if system is not None else worker_system(binding=binding)
    meter = budget_meter or BudgetMeter(budget or Budget())
    budget = meter.limits
    if max_steps is None and not budget.enabled:
        max_steps = DEFAULT_MAX_STEPS
    if max_steps is not None and max_steps < 1:
        raise ConfigError("max_steps must be positive")
    if budget.usd is not None:
        roles = [ModelRole.WORKER]
        if compact_at_bytes is not None:
            roles.append(ModelRole.SUMMARIZER)
        for role in roles:
            for route in client.router.chain(role, ctx.classification):
                spec = str(route.spec)
                if spec not in client.prices:
                    raise ConfigError(f"cost budget requires a price for {spec}")
                if (route.provider.kind == "chatgpt" or client.prices[spec] == (0, 0)) and all(
                    limit is None for limit in (max_steps, budget.tokens, budget.seconds)
                ):
                    raise ConfigError(f"cost budget for unmetered {spec} requires another limit")
    retries_left = max(0, min(binding_retries, MAX_BINDING_RETRIES))
    retried = 0
    store, sid = ctx.store, ctx.session_id
    prior = resume_events or []
    asked = next((e for e in prior if e.type == "user_message" and e.actor is Actor.USER), None)
    if asked is None:
        asked = store.append(
            ev.UserMessage(message=recorded_message(Message.user(question))),
            session_id=sid,
            actor=Actor.USER,
        )
    cause = prior[-1].id if prior else asked.id
    calls = 0
    specs: list[str] = []
    step = 0
    recorded_calls: dict[str, tuple[str, dict]] = {}
    receipts: dict[str, str] = {}
    if prior:
        system += (
            "\nContinue from the recorded tool results. The kernel may have restarted. "
            "Use saved files and evidence. Do not repeat completed operations."
        )
        accounting = list(prior)
        for e in prior:
            if e.type in ("literature_started", "subtask_started"):
                accounting.extend(store.read(e.payload["task_id"]))
            elif e.type == "tool_call_requested":
                recorded_calls[e.payload["call_id"]] = _resume_key(
                    e.payload["tool"], e.payload["args"]
                )
            elif e.type == "tool_call_finished" and not e.payload["result"].get("is_error"):
                receipts[e.payload["call_id"]] = e.id
            elif e.type == "model_call_started" and e.payload["role"] == "worker":
                step += 1
            elif e.type == "user_message" and e.actor is Actor.SYSTEM:
                retries_left = max(0, retries_left - 1)
        for e in accounting:
            p = e.parsed()
            if isinstance(p, ev.ModelCallFinished) and p.role is not ModelRole.REVIEWER:
                used = p.input_tokens + p.output_tokens
                meter.tokens += used
                meter.usd += p.cost_usd
                meter.missing_usage |= used == 0 or (budget.usd is not None and not p.cost_known)
            elif (
                isinstance(p, ev.ModelCallFailed)
                and e.actor is Actor.SYSTEM
                and p.error == "The previous process exited."
            ):
                meter.missing_usage = True
        meter.started -= max(0.0, (prior[-1].ts - prior[0].ts).total_seconds())
    if before_first_model is not None and not any(e.type == "model_call_started" for e in prior):
        await before_first_model(asked)
    compacted_through = -1
    while (max_steps is None or step < max_steps) and not meter.stop_reason():
        events = store.history(sid)
        if compact_at_bytes is not None:
            compacted_through = await compact_history(
                client,
                ctx,
                events,
                meter,
                target_bytes=compact_at_bytes,
                binding=binding,
                attempted_through=compacted_through,
                references=references,
                cause=cause,
            )
            if meter.stop_reason():
                break
            events = store.history(sid)
        history = [
            Message.system(system),
            *conversation(
                events,
                source_labels=binding,
                compacted=compact_at_bytes is not None,
                references=references,
                load_event=store.get,
            ),
        ]
        step += 1
        completion = await client.complete(
            ModelRole.WORKER,
            history,
            registry.definitions(),
            session_id=sid,
            classification=ctx.classification,
            causation_id=cause,
            on_delta=hooks.on_model_delta,
        )
        meter.record(completion)
        specs.append(str(completion.route.spec))
        logged = recorded_message(completion.message, ctx.workdir)
        said = store.append(
            ev.AssistantMessage(message=logged, model_call_id=completion.model_call_id),
            session_id=sid,
            actor=Actor.AGENT,
            causation_id=cause,
        )
        tool_calls = completion.message.tool_calls()
        if not tool_calls:
            problems = unresolved(logged.text(), Evidence.from_events(store.history(sid)))
            if (
                problems
                and retries_left > 0
                and not meter.stop_reason()
                and (max_steps is None or step < max_steps)
            ):
                retries_left -= 1
                retried += 1
                feedback = binding_feedback([(b.raw, b.problem) for b in problems])
                cause = store.append(
                    ev.UserMessage(message=Message.user(feedback)),
                    session_id=sid,
                    actor=Actor.SYSTEM,  # written by BioQuorum, not by the user
                    causation_id=said.id,
                ).id
                continue
            return TurnResult(logged, said.id, step, calls, False, specs, retried)
        try:
            for call in tool_calls:
                calls += 1
                logged_args = recorded_args(call.name, call.args, ctx.workdir)
                refusal = _resume_refusal(registry, call, logged_args, recorded_calls, receipts)
                await _call(hooks.on_tool_call, call.model_copy(update={"args": logged_args}))
                result = await invoke_by_name(
                    registry,
                    call.name,
                    call.args,
                    ctx,
                    call_id=call.call_id,
                    causation_id=said.id,
                    skip_reason=refusal or meter.stop_reason(),
                )
                await _call(hooks.on_tool_result, call, result)
        except asyncio.CancelledError:
            finished = {
                p.call_id
                for e in store.read(sid, from_seq=said.seq + 1)
                if isinstance(p := e.parsed(), ev.ToolCallFinished | ev.ToolCallFailed)
            }
            refuse_pending(
                ctx,
                [(call.call_id, call.name) for call in tool_calls if call.call_id not in finished],
                "Research stopped",
                causation_id=said.id,
            )
            raise
        cause = said.id

    # An exhausted exploration budget still allows a tool-free answer.
    reason = meter.stop_reason() or "step limit"
    cause = store.append(
        ev.ExplorationStopped(reason=reason),
        session_id=sid,
        actor=Actor.SYSTEM,
        causation_id=cause,
    ).id
    history = [
        Message.system(system),
        *conversation(
            store.history(sid),
            source_labels=binding,
            compacted=compact_at_bytes is not None,
            references=references,
            load_event=store.get,
        ),
        Message.user(
            f"{reason.capitalize()} reached. Answer now with what you have; say what is missing."
        ),
    ]
    completion = await client.complete(
        ModelRole.WORKER,
        history,
        (),
        session_id=sid,
        classification=ctx.classification,
        causation_id=cause,
        on_delta=hooks.on_model_delta,
    )
    answer = recorded_message(completion.message, ctx.workdir)
    if answer.tool_calls():
        # No tool calls may escape the final pass without a matching result in the log.
        answer = answer.model_copy(
            update={"parts": [part for part in answer.parts if not isinstance(part, ToolCallPart)]}
        )
    if not answer.text().strip():
        answer = Message.assistant(f"Could not produce a textual answer before the {reason}.")
    said = store.append(
        ev.AssistantMessage(message=answer, model_call_id=completion.model_call_id),
        session_id=sid,
        actor=Actor.AGENT,
        causation_id=cause,
    )
    return TurnResult(
        answer,
        said.id,
        step,
        calls,
        True,
        [*specs, str(completion.route.spec)],
        retried,
        reason,
    )
