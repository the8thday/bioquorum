"""Project ownership and the public scripting operations (ADR-061)."""

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import ExitStack, asynccontextmanager, contextmanager
from pathlib import Path

from bioquorum.application import candidates, materials, programs, record, usage, verify, workspace
from bioquorum.application.controls import (
    ArchivedSessionError,
    ConflictError,
    ResearchControls,
    UnverifiableRequestError,
)
from bioquorum.application.model_consent import reconcile_disclosure_hosts
from bioquorum.core.ids import is_id, new_id
from bioquorum.sdk._candidate_ledger import CandidateLedger, LedgerRow, freeze_row
from bioquorum.sdk._types import (
    Bundle,
    EvidenceValue,
    Material,
    Permission,
    Program,
    SDKError,
    Session,
    Turn,
    Usage,
)


def new_request_id() -> str:
    """Generate a receipt key that a script can save before submitting a turn."""
    return new_id()


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
        return
    except SDKError:
        raise
    except workspace.ProjectBusyError:
        error = SDKError("project_busy", "The project is owned by another operation.")
    except ArchivedSessionError:
        error = SDKError("archived", "The session is archived.")
    except ConflictError:
        error = SDKError("conflict", "The operation conflicts with the recorded state.")
    except LookupError:
        error = SDKError("not_found", "The requested record was not found.")
    except TimeoutError:
        error = SDKError("timeout", "The wait timed out.")
    except UnverifiableRequestError:
        error = SDKError(
            "invalid_request",
            "Remove sensitive text and URL fragments before using request_id, or omit request_id.",
        )
    except ValueError:
        error = SDKError("invalid_request", "The operation or input is invalid.")
    except Exception:
        error = SDKError("operation_failed", "The project operation failed.")
    # A suppressed traceback still retains the original exception and its private arguments.
    try:
        raise error from None
    except SDKError:
        error.__context__ = None
        raise


@asynccontextmanager
async def open_project(path: str | Path) -> AsyncIterator["Project"]:
    """Own an existing project until this asynchronous context exits."""
    with ExitStack() as stack:
        with _errors():
            root = workspace.find_root(Path(path))
            if root is None:
                raise SDKError("not_found", "The project was not found.")
            stack.enter_context(workspace.project_lock(root))
            controls = ResearchControls(workspace.load(root))
            stack.callback(controls.store.db.engine.dispose)
            reconcile_disclosure_hosts(controls.ws, controls.store)
            project = Project()
            project._controls = controls
            project._loop = asyncio.get_running_loop()
        try:
            with _errors():
                await controls.recover_literature()
                await controls.recover()
                await controls.recover_verification()
            yield project
        finally:
            project._controls = None

            async def drain():
                async with project._writing:
                    with _errors():
                        await controls.close()

            # ExitStack must keep the file lock even if the caller cancels during shutdown.
            cleanup = asyncio.create_task(drain())
            cancelled = False
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    cancelled = True
            cleanup.result()
            if cancelled:
                raise asyncio.CancelledError


class Project:
    """An open project, owned by the current asynchronous context."""

    def __init__(self):
        self._controls: ResearchControls | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._writing = asyncio.Lock()

    @contextmanager
    def _active(self) -> Iterator[ResearchControls]:
        controls = self._controls
        if controls is None:
            raise SDKError("closed", "Use an active open_project context.")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not self._loop:
            raise SDKError("conflict", "Use the event loop that opened this project.")
        with _errors():
            yield controls

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[ResearchControls]:
        with self._active() as controls:
            async with self._writing:
                if self._controls is None:
                    raise SDKError("closed", "Use an active open_project context.")
                yield controls

    @property
    def project_id(self) -> str:
        with self._active() as c:
            return c.ws.project_id

    @property
    def classification(self) -> str:
        with self._active() as c:
            return c.ws.classification.value

    def sessions(self, *, include_archived: bool = False) -> tuple[Session, ...]:
        with self._active() as c:
            rows = c.sessions()
            if include_archived:
                rows.extend(c.archived_sessions())
            return tuple(Session(r["id"], r["title"], r["status"] == "archived") for r in rows)

    def programs(self) -> tuple[Program, ...]:
        with self._active() as c:
            return tuple(Program(r["id"], r["name"]) for r in programs.list_programs(c))

    def candidate_ledger(self) -> CandidateLedger:
        """Read candidate records and outstanding conflicts at the current project revision."""
        with self._active() as c:
            return CandidateLedger.from_snapshot(candidates.snapshot(c))

    def candidate(self, candidate_id: str) -> LedgerRow:
        """Resolve a historical or current ID and return its immutable detail view."""
        with self._active() as c:
            return freeze_row(candidates.detail(c, candidate_id))

    def materials(self, program_id: str) -> tuple[Material, ...]:
        with self._active() as c:
            return tuple(
                Material(
                    r["id"],
                    r["material_id"],
                    r["version"],
                    r["name"],
                    r["file_id"],
                    r["hash"],
                    r["status"],
                )
                for r in materials.catalog(c, program_id)
            )

    def values(self, session_id: str) -> tuple[EvidenceValue, ...]:
        with self._active() as c:
            return tuple(EvidenceValue(**row) for row in record.bound_values(c, session_id))

    def usage(self, session_id: str) -> Usage:
        with self._active() as c:
            row = usage.report(c.ws, c.store, session_id)["session"]["total"]
            return Usage(row["calls"], row["known_usd"], row["unknown_prices"])

    async def export(self, session_id: str) -> Bundle:
        async with self._write() as c:
            row = await verify.export_bundle(c, session_id)
            return Bundle(row["id"], verify.bundle_file(c, session_id, row["id"]))

    def bundle(self, session_id: str, bundle_id: str) -> Bundle:
        with self._active() as c:
            return Bundle(bundle_id, verify.bundle_file(c, session_id, bundle_id))

    def new_session(self, title: str) -> str:
        with self._active() as c:
            if not 1 <= len(title.strip()) <= 160:
                raise ValueError("Invalid session title")
            return c.new_session(title.strip())

    def submit(
        self,
        session_id: str,
        question: str,
        *,
        attachments: Sequence[str] = (),
        request_id: str | None = None,
    ) -> Turn:
        with self._active() as c:
            if request_id is not None and (
                not is_id(request_id) or request_id != request_id.upper()
            ):
                raise ValueError("Invalid request ID")
            turn = c.submit_request(session_id, question, list(attachments), request_id)
            return self.turn(session_id, turn.id)

    def turn(self, session_id: str, turn_id: str) -> Turn:
        with self._active() as c:
            return _turn(c, session_id, turn_id)

    async def wait(self, session_id: str, turn_id: str, *, timeout: float | None = None) -> Turn:
        """Return at a terminal state or whenever a human decision is needed."""
        with self._active() as c:
            async with asyncio.timeout(timeout):
                while (state := self.turn(session_id, turn_id)).status in ("running", "queued"):
                    await c.wait_for_attention(session_id, turn_id)
                return state

    async def cancel(self, session_id: str, turn_id: str) -> Turn:
        async with self._write() as c:
            turn = _turn(c, session_id, turn_id)
            if turn.status == "awaiting_plan":
                await c.decide_plan(session_id, turn_id, approve=False)
            elif turn.status in ("running", "awaiting_permission", "queued"):
                c.require_active_session(session_id)
                live = c.tasks.get(session_id)
                if live is None or live.turn_id != turn_id:
                    raise ConflictError("The turn is not running")
                await c.stop(session_id)
            return _turn(c, session_id, turn_id)

    def resume(self, session_id: str, turn_id: str, *, checked_calls: Sequence[str] = ()) -> Turn:
        with self._active() as c:
            c.require_active_session(session_id)
            state = self.turn(session_id, turn_id)
            if state.status == "interrupted":
                c.resume(session_id, turn_id, list(checked_calls))
            elif state.status not in ("running", "awaiting_permission", "completed"):
                raise ConflictError("The turn cannot resume")
            return self.turn(session_id, turn_id)

    def decide_permission(
        self, session_id: str, request_id: str, *, grant: bool, remember: bool = False
    ) -> None:
        with self._active() as c:
            if not isinstance(grant, bool) or not isinstance(remember, bool):
                raise ValueError("Permission decisions must be boolean")
            c.decide_permission(session_id, request_id, grant, remember=remember)

    async def decide_plan(self, session_id: str, turn_id: str, *, approve: bool) -> Turn:
        async with self._write() as c:
            if not isinstance(approve, bool):
                raise ValueError("Plan decisions must be boolean")
            await c.decide_plan(session_id, turn_id, approve=approve)
            return _turn(c, session_id, turn_id)


def _turn(c: ResearchControls, session_id: str, turn_id: str) -> Turn:
    snapshot = record.snapshot(c, session_id)
    row = next((t for t in snapshot["turns"] if t["id"] == turn_id and t["seq"] >= 0), None)
    if row is None:
        raise LookupError("Turn not found")
    status = row["status"]
    live = c.tasks.get(session_id)
    pending = ()
    if live and live.turn_id == turn_id:
        pending = tuple(
            Permission(r["request_id"], r["permission"], r["target"])
            for r in snapshot["permissions"]
            if not live.permissions[r["request_id"]].done()
        )
    if pending:
        status = "awaiting_permission"
    if snapshot["pending_plan"] == turn_id:
        status = "awaiting_plan"
    return Turn(
        turn_id,
        session_id,
        status,
        pending,
        tuple(row.get("resume_checks", {})),
        row.get("error_code"),
    )
