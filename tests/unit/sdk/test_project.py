import asyncio
from pathlib import Path
from typing import Any, cast
from zipfile import ZipFile

import pytest

from bioquorum.application import research, workspace
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.sdk import API_VERSION, SDKError, new_request_id, open_project
from bioquorum.storage.events import EventStore

pytestmark = pytest.mark.anyio
EXAMPLE = Path(__file__).resolve().parents[3] / "examples/v1/projects/correction.zip"


async def test_public_records_remain_identifiable_after_reopen(tmp_path):
    with ZipFile(EXAMPLE) as archive:
        archive.extractall(tmp_path)
    async with open_project(tmp_path) as project:
        assert API_VERSION == 1
        sessions = project.sessions()
        (program,) = project.programs()
        materials = project.materials(program.id)
        assert [m.version for m in materials] == [1, 2]
        assert len({m.sha256 for m in materials}) == 2
        observations = [
            v for s in sessions for v in project.values(s.id) if v.name == "control_mean"
        ]
        assert sorted((v.value, v.unit) for v in observations) == [(3.0, "AU"), (8.0, "AU")]
        assert (
            len({v.run_id for v in observations}) == len({v.answer_id for v in observations}) == 2
        )
        sid = sessions[0].id
        bundle = await project.export(sid)
        assert project.bundle(sid, bundle.id) == bundle
        assert project.usage(sid).cost_usd is None or project.usage(sid).unknown_prices == 0
        with pytest.raises(SDKError, match="owned") as busy:
            async with open_project(tmp_path):
                pytest.fail("A second process owner must be rejected")
        assert busy.value.code == "project_busy"
    with pytest.raises(SDKError) as closed:
        project.sessions()
    assert closed.value.code == "closed"
    async with open_project(tmp_path) as again:
        assert again.bundle(sid, bundle.id).path.read_bytes() == bundle.path.read_bytes()
        assert again.sessions() == sessions


async def test_turn_retry_wait_cancel_reopen_and_resume(tmp_path, monkeypatch):
    ws = workspace.init_project(tmp_path)

    async def execute(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(research, "execute", execute)
    request = new_request_id()
    async with open_project(tmp_path) as p:
        sid = p.new_session("Trial")
        turn = p.submit(sid, "Check", request_id=request)
        assert p.submit(sid, "Check", request_id=request).id == turn.id
        with pytest.raises(SDKError) as conflict:
            p.submit(sid, "Different", request_id=request)
        assert conflict.value.code == "conflict"
        with pytest.raises(SDKError) as timed:
            await p.wait(sid, turn.id, timeout=0.01)
        assert timed.value.code == "timeout"
        assert (await p.cancel(sid, turn.id)).status == "interrupted"
        assert (await p.cancel(sid, turn.id)).status == "interrupted"
    async with open_project(tmp_path) as p:
        assert p.submit(sid, "Check", request_id=request).status == "interrupted"
        assert p.resume(sid, turn.id).status == "running"
        with pytest.raises(SDKError) as wrong:
            await p.cancel(sid, new_request_id())
        assert wrong.value.code == "not_found"
    store = EventStore(ws.database())
    assert [e.type for e in store.read(sid)].count("turn_requested") == 1
    assert [e.type for e in store.read(sid)].count("turn_finished") == 2
    store.append(ev.SessionArchived(), session_id=sid, actor=Actor.USER)
    async with open_project(tmp_path) as p:
        assert p.sessions() == ()
        assert p.sessions(include_archived=True)[0].archived
        assert p.turn(sid, turn.id).status == "interrupted"
        for op in (lambda: p.submit(sid, "Next"), lambda: p.resume(sid, turn.id)):
            with pytest.raises(SDKError) as archived:
                op()
            assert archived.value.code == "archived"
        with pytest.raises(SDKError) as archived:
            await p.export(sid)
        assert archived.value.code == "archived"


async def test_errors_expose_no_credentials_or_internal_exception(tmp_path):
    filename = "password=not-for-errors"
    with pytest.raises(SDKError) as err:
        async with open_project(tmp_path / filename):
            pytest.fail("Unexpected project")
    assert err.value.code == "not_found" and filename not in str(err.value)
    prior = ev.payload_class("turn_requested", 6).model_validate(
        {"question": "old", "permission_mode": "ask"}
    )
    upgraded = ev.upgrade_payload("turn_requested", 6, prior.model_dump())
    assert upgraded["request_id"] is None and upgraded["permission_mode"] == "ask"


def configure_model(tmp_path, classification):
    ws = workspace.init_project(tmp_path, classification=classification, use_recommended=False)
    (tmp_path / "bioquorum.toml").write_text(
        '[providers.openai]\nallowed_classifications = ["public"]\n'
        '[roles]\nworker = "openai:scripted-test"\nreviewer = "openai:scripted-test"\n'
    )
    return ws


async def test_permission_denial_and_unknown_cost_use_real_application_events(
    tmp_path, monkeypatch
):
    from bioquorum.core.enums import Classification, MessageRole, ModelRole
    from bioquorum.core.messages import Message, ToolCallPart
    from bioquorum.models.client import ModelClient

    ws = configure_model(tmp_path, Classification.PUBLIC)

    async def respond(self, route, messages, tools, on_delta=None, effort=None):
        tokens = dict(input_tokens=10, output_tokens=8, cache_read_tokens=0, cache_write_tokens=0)
        if route.role is ModelRole.REVIEWER:
            return Message.assistant('{"claims": []}'), tokens
        if messages[-1].role is MessageRole.TOOL:
            return Message.assistant("The requested download was declined."), tokens
        return Message(
            role=MessageRole.ASSISTANT,
            parts=[
                ToolCallPart(
                    call_id="lookup", name="download_file", args={"url": "https://example.org/a"}
                )
            ],
        ), tokens

    monkeypatch.setattr(ModelClient, "_call", respond)
    async with open_project(tmp_path) as p:
        sid = p.new_session("Permissions")
        t = p.submit(sid, "Check the source")
        state = await p.wait(sid, t.id, timeout=4)
        assert state.status == "awaiting_permission"
        (pending,) = state.permissions
        assert pending.permission == "network"
        with pytest.raises(SDKError) as invalid:
            p.decide_permission(sid, pending.id, grant=cast(Any, "false"))
        assert invalid.value.code == "invalid_request"
        assert p.turn(sid, t.id).permissions == state.permissions
        p.decide_permission(sid, pending.id, grant=False)
        assert (await p.wait(sid, t.id, timeout=4)).status == "completed"
        totals = p.usage(sid)
        assert totals.calls >= 2 and totals.unknown_prices == totals.calls
        assert totals.cost_usd is None and totals.known_usd == 0
    events = EventStore(ws.database()).read(sid)
    assert any(e.type == "permission_decided" and not e.payload["granted"] for e in events)
    assert any(e.type == "tool_call_failed" for e in events)


async def test_classification_denial_stays_failed_without_a_model_call(tmp_path, monkeypatch):
    from bioquorum.core.enums import Classification
    from bioquorum.models.client import ModelClient

    ws = configure_model(tmp_path, Classification.CONFIDENTIAL)

    async def no_transport(*args, **kwargs):
        pytest.fail("The model transport must not be reached")

    monkeypatch.setattr(ModelClient, "_call", no_transport)
    async with open_project(tmp_path) as p:
        sid = p.new_session("Clearance")
        t = p.submit(sid, "Check")
        outcome = await p.wait(sid, t.id, timeout=4)
        assert outcome.status == "failed" and outcome.error == "policy_denied"
        assert p.usage(sid).calls == 0
    store = EventStore(ws.database())
    assert any(e.type == "error" and e.payload["policy_violation"] for e in store.read(sid))
    assert not any(e.type == "model_call_started" for e in store.read(sid))


async def test_sdk_uses_existing_consent_and_stops_after_withdrawal(tmp_path, monkeypatch):
    from bioquorum.application.model_consent import disclosure_status, set_disclosure
    from bioquorum.core.enums import Classification, ModelRole
    from bioquorum.core.messages import Message
    from bioquorum.models.client import ModelClient

    ws = workspace.init_project(
        tmp_path, classification=Classification.CONFIDENTIAL, use_recommended=False
    )
    (tmp_path / "bioquorum.toml").write_text(
        '[providers.openai]\nallowed_classifications = ["confidential"]\n'
        '[roles]\nworker = "openai:fixture"\nreviewer = "openai:fixture"\n'
    )
    ws = workspace.load(tmp_path)
    store = EventStore(ws.database())
    roles = []

    async def offline(self, route, *args, **kwargs):
        roles.append(route.role)
        answer = '{"claims": []}' if route.role == ModelRole.REVIEWER else "Offline test."
        return Message.assistant(answer), {
            "input_tokens": 3,
            "output_tokens": 2,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        }

    monkeypatch.setattr(ModelClient, "_call", offline)

    async def run_turn():
        async with open_project(tmp_path) as p:
            sid = p.new_session("Private fixture")
            turn = p.submit(sid, "Check this example")
            return sid, await p.wait(sid, turn.id, timeout=4)

    _, denied = await run_turn()
    assert denied.error == "policy_denied" and not roles
    notice = disclosure_status(ws, store, "openai")
    grant = set_disclosure(
        ws,
        store,
        "openai",
        grant=True,
        endpoint_host=notice["endpoint_host"],
        classification=ws.classification,
        prior_revision=notice["revision"],
    )
    sid, accepted = await run_turn()
    assert accepted.status == "completed" and ModelRole.WORKER in roles
    started = store.read(sid, types=["model_call_started"])
    assert started and all(e.payload["disclosure_consent_id"] == grant["grant_id"] for e in started)
    set_disclosure(
        ws,
        store,
        "openai",
        grant=False,
        endpoint_host=notice["endpoint_host"],
        classification=ws.classification,
        prior_revision=grant["revision"],
    )
    roles.clear()
    _, revoked = await run_turn()
    assert revoked.error == "policy_denied" and not roles
    assert len(store.read(None, types=["model_disclosure_consented"])) == 1


async def test_context_waits_for_export_before_releasing_project(tmp_path, monkeypatch):
    from bioquorum.application import verify

    entered, finish = asyncio.Event(), asyncio.Event()
    original = verify.export_bundle

    async def hold_export(*args, **kwargs):
        entered.set()
        await finish.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(verify, "export_bundle", hold_export)
    with ZipFile(EXAMPLE) as archive:
        archive.extractall(tmp_path)

    async def owner():
        async with open_project(tmp_path) as p:
            task = asyncio.create_task(p.export(p.sessions()[0].id))
            await entered.wait()
        return await task

    owner_task = asyncio.create_task(owner())
    try:
        await entered.wait()
        await asyncio.sleep(0)
        with pytest.raises(SDKError) as busy:
            async with open_project(tmp_path):
                pytest.fail("The pending export still owns the project")
        assert busy.value.code == "project_busy"
    finally:
        finish.set()
        result = await owner_task
    assert result.path.exists()


async def test_cancelled_context_drains_export_and_keeps_lock_until_drain(tmp_path, monkeypatch):
    from bioquorum.application import verify

    with ZipFile(EXAMPLE) as archive:
        archive.extractall(tmp_path)
    entered, finish = asyncio.Event(), asyncio.Event()
    original = verify.export_bundle
    exports = []

    async def delayed(*args, **kwargs):
        entered.set()
        await finish.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(verify, "export_bundle", delayed)

    async def owner():
        async with open_project(tmp_path) as p:
            exports.append(asyncio.create_task(p.export(p.sessions()[0].id)))
            await entered.wait()

    closing = asyncio.create_task(owner())
    await entered.wait()
    await asyncio.sleep(0)
    try:
        for _ in range(2):
            closing.cancel()
            await asyncio.sleep(0)
        with pytest.raises(SDKError) as error:
            async with open_project(tmp_path):
                pass
        assert error.value.code == "project_busy"
    finally:
        finish.set()
        await asyncio.gather(closing, return_exceptions=True)
        bundle = await exports[0]
    assert closing.cancelled() and bundle.path.is_file()
    async with open_project(tmp_path) as reopened:
        assert reopened.bundle(reopened.sessions()[0].id, bundle.id).id == bundle.id


async def test_project_handle_rejects_foreign_loops_and_threads_before_writing(tmp_path):
    workspace.init_project(tmp_path)
    async with open_project(tmp_path) as project:

        async def foreign():
            return project.new_session("Wrong loop")

        with pytest.raises(SDKError) as wrong_loop:
            await asyncio.to_thread(lambda: asyncio.run(foreign()))
        assert wrong_loop.value.code == "conflict"
        with pytest.raises(SDKError) as thread:
            await asyncio.to_thread(project.new_session, "No loop")
        assert thread.value.code == "conflict"
        assert project.sessions() == ()


async def test_existing_submission_receipt_is_readable_after_archive(tmp_path, monkeypatch):
    ws = workspace.init_project(tmp_path)

    async def held(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(research, "execute", held)
    key = new_request_id()
    async with open_project(tmp_path) as p:
        sid = p.new_session("Archive")
        turn = p.submit(sid, "Review", request_id=key)
        await p.cancel(sid, turn.id)
    store = EventStore(ws.database())
    store.append(ev.SessionArchived(), session_id=sid, actor=Actor.USER)
    prior = store.last_seq(sid)
    async with open_project(tmp_path) as p:
        assert p.submit(sid, "Review", request_id=key).id == turn.id
        with pytest.raises(SDKError) as archived:
            p.submit(sid, "New work", request_id=new_request_id())
        assert archived.value.code == "archived"
    assert store.last_seq(sid) == prior


async def test_values_return_only_bindings_visible_in_answer_paragraphs(tmp_path):
    from bioquorum.application import record
    from bioquorum.application.controls import ResearchControls
    from bioquorum.core.messages import Message

    with ZipFile(EXAMPLE) as archive:
        archive.extractall(tmp_path)
    controls = ResearchControls(workspace.load(tmp_path))
    sid = next(row["id"] for row in controls.sessions() if record.bound_values(controls, row["id"]))
    answer = controls.store.append(
        ev.AssistantMessage(message=Message.assistant("A truncated marker {{\n control_mean}}.")),
        actor=Actor.AGENT,
        session_id=sid,
    )
    page = next(a for a in record.snapshot(controls, sid)["answers"] if a["id"] == answer.id)
    assert not any("ref" in part for p in page["paragraphs"] for part in p["segments"])
    async with open_project(tmp_path) as project:
        assert not any(v.answer_id == answer.id for v in project.values(sid))


async def test_sdk_error_does_not_retain_underlying_provider_exception(tmp_path, monkeypatch):
    workspace.init_project(tmp_path)

    def fail(*args, **kwargs):
        raise OSError("private fixture credential")

    monkeypatch.setattr(workspace, "load", fail)
    with pytest.raises(SDKError) as failure:
        async with open_project(tmp_path):
            pass
    assert failure.value.code == "operation_failed"
    assert failure.value.__cause__ is None and failure.value.__context__ is None


async def test_cancelling_the_cancel_caller_still_finalizes_unstarted_turn(tmp_path, monkeypatch):
    ws = workspace.init_project(tmp_path)

    async def held(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(research, "execute", held)
    async with open_project(tmp_path) as project:
        sid = project.new_session("Cancellation race")
        key = new_request_id()

        async def stop_immediately():
            turn = project.submit(sid, "Check once", request_id=key)
            caller = asyncio.current_task()
            assert caller is not None
            asyncio.get_running_loop().call_soon(caller.cancel)
            await project.cancel(sid, turn.id)

        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(stop_immediately())
        assert project.submit(sid, "Check once", request_id=key).status == "interrupted"
        next_turn = project.submit(sid, "Next")
        assert (await project.cancel(sid, next_turn.id)).status == "interrupted"
    assert len(EventStore(ws.database()).read(sid, types=["turn_finished"])) == 2


async def test_sdk_reports_policy_denied_when_transport_retry_loses_disclosure(
    tmp_path, monkeypatch
):
    import httpx2

    from bioquorum.application.model_consent import disclosure_status, set_disclosure
    from bioquorum.core.enums import Classification

    level = Classification.CONFIDENTIAL
    workspace.init_project(tmp_path, classification=level, use_recommended=False)
    (tmp_path / "bioquorum.toml").write_text(
        '[providers.lab]\nkind = "openai-compatible"\napi_key = "none"\n'
        'base_url = "https://retry.test/v1"\nallowed_classifications = ["confidential"]\n'
        '[roles]\nworker = "lab:m"\n'
    )
    ws = workspace.load(tmp_path)
    store = EventStore(ws.database())

    def decide(grant):
        state = disclosure_status(ws, store, "lab")
        set_disclosure(
            ws,
            store,
            "lab",
            grant=grant,
            endpoint_host=state["endpoint_host"],
            classification=level,
            prior_revision=state["revision"],
        )

    decide(True)
    sent = []

    async def respond(_transport, request):
        sent.append(request.url.host)
        decide(False)
        return httpx2.Response(503, headers={"retry-after-ms": "1"})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    async with open_project(tmp_path) as project:
        sid = project.new_session("Retry")
        turn = project.submit(sid, "Test")
        outcome = await project.wait(sid, turn.id, timeout=10)
    assert sent == ["retry.test"]
    assert outcome.status == "failed" and outcome.error == "policy_denied"
    violations = [e for e in store.read(sid, types=["error"]) if e.payload["policy_violation"]]
    [started] = store.read(sid, types=["model_call_started"])
    assert len(violations) == 1 and violations[0].causation_id == started.id


async def test_retry_never_equates_questions_after_lossy_redaction(tmp_path, monkeypatch):
    ws = workspace.init_project(tmp_path)

    async def held(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(research, "execute", held)
    question = "Summarize https://example.org/report"
    key = new_request_id()
    async with open_project(tmp_path) as p:
        sid = p.new_session("Receipts")
        with pytest.raises(SDKError, match="request_id") as invalid:
            p.submit(sid, question + "#compound-A", request_id=key)
        assert invalid.value.code == "invalid_request"
        turn = p.submit(sid, question, request_id=key)
        assert p.submit(sid, question, request_id=key).id == turn.id
        for changed, attachments in (
            (question + "#compound-B", ()),
            (question + "?token=private", ()),
            (question, ("other-file",)),
        ):
            with pytest.raises(SDKError) as conflict:
                p.submit(sid, changed, request_id=key, attachments=attachments)
            assert conflict.value.code == "conflict"
        await p.cancel(sid, turn.id)
        plain = p.submit(sid, question + "#compound-C")
        await p.cancel(sid, plain.id)
    logged = EventStore(ws.database()).read(sid, types=["turn_requested"])
    assert len(logged) == 2
    assert "compound" not in repr(logged) and "token=private" not in repr(logged)


@pytest.mark.parametrize("worker", ["openai:fixture", None])
async def test_resuming_after_worker_consent_revocation_reports_policy_denied(
    tmp_path, monkeypatch, worker
):
    from bioquorum.application.controls import ResearchControls
    from bioquorum.application.model_consent import disclosure_status, set_disclosure
    from bioquorum.core.enums import Classification
    from bioquorum.models.client import ModelClient

    workspace.init_project(
        tmp_path, classification=Classification.CONFIDENTIAL, use_recommended=False
    )
    (tmp_path / "bioquorum.toml").write_text(
        '[providers.openai]\nallowed_classifications = ["confidential"]\n'
        '[roles]\nworker = "openai:fixture"\nreviewer = "openai:fixture"\n'
    )
    ws = workspace.load(tmp_path)
    controls = ResearchControls(ws)
    store = controls.store

    async def no_transport(*args, **kwargs):
        pytest.fail("Revoked models must never receive a request")

    monkeypatch.setattr(ModelClient, "_call", no_transport)

    def consent(grant):
        notice = disclosure_status(ws, store, "openai")
        set_disclosure(
            ws,
            store,
            "openai",
            grant=grant,
            endpoint_host=notice["endpoint_host"],
            classification=ws.classification,
            prior_revision=notice["revision"],
        )

    consent(True)
    sid = controls.new_session("Resume")
    turn = controls.submit(sid, "Review", worker_model=worker)
    await controls.close()
    consent(False)
    async with open_project(tmp_path) as p:
        assert p.turn(sid, turn.id).status == "interrupted"
        p.resume(sid, turn.id)
        failed = await p.wait(sid, turn.id, timeout=4)
        assert failed.status == "failed" and failed.error == "policy_denied"
    async with open_project(tmp_path) as reopened:
        assert reopened.turn(sid, turn.id).error == "policy_denied"
    failure = store.read(sid, types=["turn_finished"])[-1]
    assert failure.payload["error_code"] == "policy_denied"
    assert not store.read(sid, types=["model_call_started"])
    assert any(e.payload.get("policy_violation") for e in store.read(sid, types=["error"]))


def test_turn_failure_code_upgrades_without_rewriting_old_payload():
    old = {"turn_id": "legacy", "outcome": "failed", "error": "Legacy failure"}
    upgraded = ev.upgrade_payload("turn_finished", 1, old)
    assert upgraded["error_code"] is None
    assert "error_code" not in old
