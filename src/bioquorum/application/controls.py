"""Drive asynchronous research while recording all user-visible transitions."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from bioquorum.agent import Hooks
from bioquorum.application import model_setup, recovery, research, turn_requests
from bioquorum.application import workspace as wsp
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, PermissionClass, PermissionScope
from bioquorum.core.ids import new_id
from bioquorum.models import Router
from bioquorum.models.routing import WorkerDeniedError
from bioquorum.policy.classification import PolicyViolation
from bioquorum.policy.permissions import Decision, PermissionPolicy, PermissionRequest
from bioquorum.policy.secrets import redact
from bioquorum.runtime.manager import KernelFactory, SessionKernels
from bioquorum.storage.events import EventStore
from bioquorum.tools import ToolRegistry, default_registry

Outcome = Literal["completed", "failed", "interrupted", "declined"]


class ConflictError(ValueError):
    pass


class ArchivedSessionError(ConflictError):
    pass


class UnverifiableRequestError(ValueError):
    """A durable retry key requires input that can be recorded without loss."""


@dataclass
class LiveTurn:
    task: asyncio.Task[None]
    turn_id: str
    stopping: bool = False
    characters: int = 0
    permissions: dict[str, asyncio.Future[Decision]] = field(default_factory=dict)
    policy: PermissionPolicy | None = None
    permission_ready: asyncio.Event = field(default_factory=asyncio.Event)


def session_grants(events: list[ev.Event]) -> list[tuple[PermissionClass, str]]:
    """Session-scoped grants still in force, derived from this session's own events.

    Inherited (forked) events are excluded, and a ``session_permissions_reset`` ends every
    grant decided before it (ADR-051).
    """
    grants: dict[tuple[PermissionClass, str], None] = {}
    for event in events:
        if event.seq < 0:
            continue
        payload = event.parsed()
        if isinstance(payload, ev.SessionPermissionsReset):
            grants.clear()
        elif (
            isinstance(payload, ev.PermissionDecided)
            and payload.granted
            and payload.scope is PermissionScope.SESSION
        ):
            grants[(payload.permission, payload.target)] = None
    return list(grants)


class ResearchControls:
    def __init__(
        self,
        workspace: wsp.Workspace,
        *,
        make_client: research.ClientFactory = research.model_client,
        kernel_factory: KernelFactory | None = None,
        registry_factory: Callable[[], ToolRegistry] = default_registry,
        store: EventStore | None = None,
        demo: bool = False,
    ) -> None:
        self.ws = workspace
        self.store = store if store is not None else EventStore(workspace.database())
        self.make_client = make_client
        self.kernel_factory = kernel_factory
        self.session_kernels = SessionKernels()
        self.registry_factory = registry_factory
        self.demo = demo
        self.tasks: dict[str, LiveTurn] = {}
        self.reviewing = False

    def _filter_sessions(self, rows: list[dict], query: str = "") -> list[dict]:
        term = query.strip().casefold()
        if not term:
            return rows

        def matches(sid: str) -> bool:
            for event in self.store.history(sid):
                if isinstance(p := event.parsed(), ev.TurnRequested):
                    question = p.question
                elif event.actor is Actor.USER and isinstance(p, ev.UserMessage):
                    question = p.message.text()
                else:
                    continue
                if term in question.casefold():
                    return True
            return False

        return [row for row in rows if term in row["title"].casefold() or matches(row["id"])]

    def sessions(self, query: str = "") -> list[dict]:
        rows = [
            r for r in self.store.list_sessions(self.ws.project_id) if r["status"] != "archived"
        ]
        return self._filter_sessions(rows, query)

    def archived_sessions(self, query: str = "") -> list[dict]:
        rows = [
            r for r in self.store.list_sessions(self.ws.project_id) if r["status"] == "archived"
        ]
        return self._filter_sessions(rows, query)

    def rename(self, sid: str, title: str) -> None:
        events = self.require_active_session(sid)
        title = redact(title.strip())
        if not 1 <= len(title) <= 160:
            raise ValueError("Enter a title between 1 and 160 characters")
        self._append(sid, ev.SessionTitleSet(title=title), Actor.USER, events[-1].id)

    def archive(self, sid: str) -> None:
        events = self.require_session(sid)
        if is_archived(events):
            return
        self.ensure_idle()
        if self.pending(events):
            raise ConflictError("Decide the pending plan before archiving")
        self._append(sid, ev.SessionArchived(), Actor.USER, events[-1].id)

    def unarchive(self, sid: str) -> None:
        events = self.require_session(sid)
        if not is_archived(events):
            return
        self._append(sid, ev.SessionUnarchived(), Actor.USER, events[-1].id)

    def require_active_session(self, sid: str) -> list[ev.Event]:
        events = self.require_session(sid)
        if is_archived(events):
            raise ArchivedSessionError("Session is archived")
        return events

    def check_session(self, sid: str) -> None:
        self._check_root(self.store.read(sid, to_seq=0))

    def require_session(self, sid: str) -> list[ev.Event]:
        events = self.store.read(sid)
        self._check_root(events)
        return events

    def _check_root(self, events: list[ev.Event]) -> None:
        if not events:
            raise LookupError("Session not found")
        root = events[0].parsed()
        if (
            not isinstance(root, ev.SessionCreated | ev.SessionForked)
            or root.project_id != self.ws.project_id
        ):
            raise LookupError("Session not found")

    def new_session(self, title: str) -> str:
        return wsp.start_session(self.ws, self.store, title)

    def _append(self, sid: str, payload: ev.EventPayload, actor: Actor, cause: str) -> ev.Event:
        return self.store.append(payload, session_id=sid, actor=actor, causation_id=cause)

    def _finish(
        self,
        sid: str,
        turn_id: str,
        outcome: Outcome,
        error: str = "",
        *,
        error_code: ev.TurnErrorCode | None = None,
    ) -> None:
        self._append(
            sid,
            ev.TurnFinished(turn_id=turn_id, outcome=outcome, error=error, error_code=error_code),
            Actor.SYSTEM,
            turn_id,
        )

    @staticmethod
    def pending(events: list[ev.Event]) -> tuple[ev.Event, ev.PlanProposed] | None:
        return turn_requests.pending(events)

    def ensure_idle(self) -> None:
        if self.tasks or self.reviewing:
            raise ConflictError("A research operation is already running in this project")

    def fork(self, sid: str, title: str) -> str:
        self.ensure_idle()
        events = self.require_session(sid)
        if self.pending(events):
            raise ConflictError("Decide the pending plan before forking")
        child = new_id()
        self.store.append(
            ev.SessionForked(
                project_id=self.ws.project_id,
                parent_session_id=sid,
                forked_at_seq=events[-1].seq,
                title=title,
            ),
            session_id=child,
            actor=Actor.USER,
        )
        return child

    def model_router(self) -> Router:
        return Router.for_project(self.ws.models_config(), self.store, self.ws.project_id)

    def worker_models(self) -> list[dict]:
        if self.demo:
            return []
        return model_setup.worker_choices(self.model_router(), self.ws.classification)

    def default_worker(self) -> str | None:
        if self.demo:
            return None
        return model_setup.default_worker(self.model_router(), self.ws.classification)

    def project_permissions(self) -> list[dict]:
        """Active project-level grants shown in the composer permission popover (ADR-051)."""
        if self.demo:
            return []
        policy = wsp.default_permissions(self.ws, allow=[], servers=self.ws.mcp_servers())
        return [
            {
                "permission": g.permission.value,
                "target": g.target,
                "scope": g.scope.value,
            }
            for g in policy.grants()
        ]

    async def draft_plan(self, sid: str, question: str) -> dict:
        self.ensure_idle()
        events = self.require_active_session(sid)
        if self.demo or self.pending(events):
            raise ConflictError("This session cannot draft another plan right now")
        question = redact(question.strip())
        if not 1 <= len(question) <= 12000:
            raise ValueError("Enter a research question between 1 and 12000 characters")
        self.reviewing = True
        try:
            draft = await turn_requests.draft_plan(self, sid, question, events[-1].id)
            self._append(sid, draft, Actor.AGENT, events[-1].id)
            return draft.model_dump()
        finally:
            self.reviewing = False

    def submit_request(
        self, sid: str, question: str, attachments: list[str], request_id: str | None
    ) -> ev.Event:
        """Submit a direct turn or retrieve the original receipt while owning the project."""
        if request_id is not None:
            question = question.strip()
            lossless = redact(question) == question
            for event in self.require_session(sid):
                if event.type != "turn_requested" or event.payload.get("request_id") != request_id:
                    continue
                if (
                    not lossless
                    or event.payload["question"] != question
                    or event.payload["attachments"] != list(dict.fromkeys(attachments))
                ):
                    raise ConflictError("The request ID already identifies another submission")
                return event
            if not lossless:
                raise UnverifiableRequestError
        return self.submit(sid, question, attachments=attachments, _request_id=request_id)

    def submit(
        self,
        sid: str,
        question: str,
        *,
        steps: list[str] | None = None,
        worker_model: str | None = None,
        references: list[ev.TurnReference] | None = None,
        attachments: list[str] | None = None,
        reasoning_effort: ev.ReasoningEffort | None = None,
        permission_mode: ev.PermissionMode | None = None,
        _request_id: str | None = None,
    ) -> ev.Event:
        self.ensure_idle()
        events = self.require_active_session(sid)
        if self.pending(events):
            raise ConflictError("Decide the pending plan before submitting a question")
        turn = turn_requests.record_request(
            self,
            sid,
            events,
            question,
            steps=steps,
            worker_model=worker_model,
            references=references,
            attachments=attachments,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            request_id=_request_id,
        )
        if turn.payload["plan_id"] is None:
            self._start(sid, turn, None)
        return turn

    async def decide_plan(self, sid: str, turn_id: str, *, approve: bool, reason: str = "") -> None:
        self.ensure_idle()
        pending = self.pending(self.require_active_session(sid))
        if pending is None or pending[0].id != turn_id:
            raise ConflictError("That plan is no longer pending")
        turn, plan = pending
        if approve:
            self._append(sid, ev.PlanApproved(plan_id=plan.plan_id), Actor.USER, turn_id)
            self._start(sid, turn, plan)
        else:
            self._append(
                sid, ev.PlanAbandoned(plan_id=plan.plan_id, reason=reason), Actor.USER, turn_id
            )
            self._finish(sid, turn_id, "declined")

    def resume(self, sid: str, turn_id: str, checked_calls: list[str] | None = None) -> None:
        self.ensure_idle()
        point = recovery.checkpoint(self.require_active_session(sid))
        if point is None or point.request.id != turn_id:
            raise ConflictError("Only the latest interrupted research turn can be resumed")
        if set(checked_calls or []) != point.uncertain.keys():
            raise ConflictError("Verify the outcome of the interrupted tools before continuing")
        self._start(sid, point.request, point.plan, point)

    def _start(
        self,
        sid: str,
        turn: ev.Event,
        plan: ev.PlanProposed | None,
        point: recovery.Checkpoint | None = None,
    ) -> None:
        request = turn.parsed()
        assert isinstance(request, ev.TurnRequested)
        if point is None:
            self._append(sid, ev.TurnStarted(turn_id=turn.id), Actor.SYSTEM, turn.id)
        else:
            self._append(
                sid,
                ev.TurnResumed(turn_id=turn.id, checked_calls=sorted(point.uncertain)),
                Actor.USER,
                turn.id,
            )
        task = asyncio.create_task(
            self._run(
                sid,
                turn.id,
                request.question,
                plan,
                request.worker_model,
                point,
                effort=request.reasoning_effort,
                permission_mode=request.permission_mode,
            )
        )
        self.tasks[sid] = LiveTurn(task, turn.id)

    async def _run(
        self,
        sid: str,
        turn_id: str,
        question: str,
        plan: ev.PlanProposed | None,
        worker_model: str | None,
        point: recovery.Checkpoint | None = None,
        *,
        effort: str | None = None,
        permission_mode: ev.PermissionMode | None = None,
    ) -> None:
        live = self.tasks[sid]

        async def ask(req: PermissionRequest) -> Decision:
            assert req.request_id is not None
            future: asyncio.Future[Decision] = asyncio.get_running_loop().create_future()
            live.permissions[req.request_id] = future
            live.permission_ready.set()
            try:
                return await future
            finally:
                live.permissions.pop(req.request_id, None)
                if not live.permissions:
                    live.permission_ready.clear()

        def on_delta(text: str) -> None:
            live.characters += len(text)

        try:
            client = self.make_client(self.ws, self.store)
            if worker_model is not None:
                client = client.with_worker(worker_model, self.ws.classification, session_id=sid)
            if effort is not None:
                client = client.with_reasoning(effort)
            remembered = session_grants(self.store.history(sid))

            def policy(servers: list) -> PermissionPolicy:
                rules = wsp.default_permissions(self.ws, allow=[], servers=servers, ask=ask)
                if permission_mode == "full":
                    for perm in PermissionClass:
                        rules.grant(perm, "*", PermissionScope.SESSION, session_id=sid)
                elif permission_mode == "auto" and self.ws.classification is Classification.PUBLIC:
                    rules.grant(
                        PermissionClass.CONNECTOR, "*", PermissionScope.SESSION, session_id=sid
                    )
                    rules.grant(
                        PermissionClass.NETWORK, "*", PermissionScope.SESSION, session_id=sid
                    )
                for permission, target in remembered:
                    rules.grant(permission, target, PermissionScope.SESSION, session_id=sid)
                for permission, target in self.ws.config.get("permissions", {}).get("revoked", []):
                    rules.revoke(PermissionClass(permission), target)
                live.policy = rules
                return rules

            answer_id = point.answer_id if point else None
            if answer_id is None:
                turn = await research.execute(
                    self.ws,
                    self.store,
                    sid,
                    question,
                    client=client,
                    plan=plan,
                    resume_events=point.events if point else None,
                    hooks=Hooks(
                        on_model_delta=on_delta if self.ws.agent_options().stream else None
                    ),
                    permissions=policy,
                    kernel_factory=self.kernel_factory,
                    session_kernels=self.session_kernels,
                    registry_factory=self.registry_factory,
                )
                answer_id = turn.answer_event_id
            if not point or not point.reviewed:
                try:
                    reviewed = await research.audit(
                        self.ws, self.store, sid, client, answer_event_id=answer_id
                    )
                    self._check_failures(sid, answer_id, reviewed.errors)
                except Exception as exc:
                    self._check_failures(sid, answer_id, [str(exc)])
            self._finish(sid, turn_id, "completed")
        except asyncio.CancelledError:
            self._finish(sid, turn_id, "interrupted")
            raise
        except Exception as exc:
            self._finish(
                sid,
                turn_id,
                "failed",
                redact(str(exc))[:600],
                error_code="policy_denied"
                if isinstance(exc, PolicyViolation | WorkerDeniedError)
                else "research_failed",
            )
        finally:
            self.tasks.pop(sid, None)

    def _check_failures(self, sid: str, cause: str, errors: list[str]) -> None:
        for message in errors:
            self._append(
                sid,
                ev.ErrorOccurred(where="review", error=redact(message)[:600]),
                Actor.REVIEWER,
                cause,
            )

    async def review(self, sid: str, answer_id: str, *, online_citations: bool = False) -> None:
        self.ensure_idle()
        events = self.require_active_session(sid)
        if online_citations and (self.demo or self.ws.classification != Classification.PUBLIC):
            raise ValueError("Online citation review requires a live Public project")
        if not any(
            e.id == answer_id
            and isinstance(p := e.parsed(), ev.AssistantMessage)
            and p.message.text().strip()
            and not p.message.tool_calls()
            for e in events
        ):
            raise LookupError("Answer not found in this session")
        self.reviewing = True
        try:
            result = await research.audit(
                self.ws,
                self.store,
                sid,
                self.make_client(self.ws, self.store),
                answer_event_id=answer_id,
                online_citations=online_citations,
            )
            self._check_failures(sid, answer_id, result.errors)
        except Exception as exc:
            self._check_failures(sid, answer_id, [str(exc)])
            raise ConflictError("Review failed. See the activity log.") from None
        finally:
            self.reviewing = False

    def decide_permission(
        self, sid: str, request_id: str, grant: bool, *, remember: bool = False
    ) -> None:
        """``remember`` grants the same permission and target for the rest of the session."""
        self.require_active_session(sid)
        live = self.tasks.get(sid)
        future = live.permissions.get(request_id) if live else None
        if future is None or future.done():
            raise ConflictError("That permission is no longer pending")
        if remember and not grant:
            raise ValueError("Only an allowed permission can be remembered")
        scope = (PermissionScope.SESSION if remember else PermissionScope.ONCE) if grant else None
        future.set_result(Decision(granted=grant, scope=scope))

    def reset_session_permissions(self, sid: str) -> None:
        """End this session's remembered grants, including those of a running turn."""
        events = self.require_active_session(sid)
        if not session_grants(events):
            raise ConflictError("This session has no remembered permissions")
        self._append(sid, ev.SessionPermissionsReset(), Actor.USER, events[-1].id)
        live = self.tasks.get(sid)
        if live is not None and live.policy is not None:
            live.policy.revoke_scope(PermissionScope.SESSION)

    async def wait_for_attention(self, sid: str, turn_id: str) -> None:
        """Wake when this live turn finishes or its permission gate needs a decision."""
        live = self.tasks.get(sid)
        if live is None or live.turn_id != turn_id:
            raise ConflictError("This process does not own the running turn")
        permission = asyncio.create_task(live.permission_ready.wait())
        try:
            await asyncio.wait({permission, live.task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            permission.cancel()
            await asyncio.gather(permission, return_exceptions=True)

    async def stop(self, sid: str) -> None:
        self.require_active_session(sid)
        live = self.tasks.get(sid)
        if live is None or live.stopping:
            raise ConflictError("No running research turn to stop")
        live.stopping = True
        live.task.cancel()
        try:
            await asyncio.gather(live.task, return_exceptions=True)
        finally:
            if live.task.done() and self.tasks.get(sid) is live:
                # Neither an unstarted turn nor a cancelled caller can finish this later.
                self._finish(sid, live.turn_id, "interrupted")
                del self.tasks[sid]

    async def reset_session_kernels(self) -> None:
        previous, self.session_kernels = self.session_kernels, SessionKernels()
        await previous.close()

    async def close(self) -> None:
        for sid in list(self.tasks):
            if sid in self.tasks and not self.tasks[sid].stopping:
                await self.stop(sid)

        await self.session_kernels.close()

    async def recover(self) -> None:
        await recovery.recover_turns(self)

    async def recover_literature(self) -> None:
        await recovery.recover_literature(self)

    async def recover_verification(self) -> None:
        await recovery.recover_verification(self)

    async def _recover_calls(self, sid: str, events: list[ev.Event]) -> None:
        await recovery.recover_calls(self, sid, events)


def is_archived(events: list[ev.Event]) -> bool:
    """Return True when the latest archive lifecycle event marks the session archived."""
    for event in reversed(events):
        if event.type == ev.SessionArchived.event_type:
            return True
        if event.type == ev.SessionUnarchived.event_type:
            return False
    return False
