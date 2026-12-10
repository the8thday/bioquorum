import pytest

from bioquorum.application.controls import ResearchControls
from bioquorum.application.workspace import init_project
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, MessageRole
from bioquorum.core.messages import Message

pytestmark = pytest.mark.anyio


async def test_plan_gate_and_fork(tmp_path):
    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Original")
    event = controls.submit(sid, "Compare evidence", steps=["Gather sources"])
    assert controls.store.read(sid)[-1].type == "plan_proposed"
    assert not controls.tasks
    await controls.decide_plan(sid, event.id, approve=False, reason="Refine scope")
    assert not controls.tasks
    controls.store.append(
        ev.UserMessage(message=Message.user("Parent")), session_id=sid, actor=Actor.USER
    )
    child = controls.fork(sid, "Alternative")
    controls.store.append(
        ev.UserMessage(message=Message.user("Later")), session_id=sid, actor=Actor.USER
    )
    assert [
        payload.message.text()
        for e in controls.store.history(child)
        if isinstance(payload := e.parsed(), ev.UserMessage)
    ] == ["Parent"]


async def wait_for(predicate):
    import asyncio

    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


async def test_interrupt_pending_permission_and_continue(tmp_path):
    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel

    from bioquorum.core.enums import Classification
    from bioquorum.models import ModelClient, ModelsConfig, Router

    cfg = ModelsConfig.from_dict(
        {
            "providers": {"deepseek": {}},
            "roles": {"worker": "deepseek:worker", "reviewer": "deepseek:reviewer"},
        }
    )

    def script(messages, info):
        parts = [p for message in messages for p in message.parts]
        if any(
            "split a research assistant" in p.content
            for p in parts
            if isinstance(p, pa.SystemPromptPart)
        ):
            return pa.ModelResponse(parts=[pa.TextPart(content='{"claims": []}')])
        latest = [p.content for p in parts if isinstance(p, pa.UserPromptPart)][-1]
        if latest == "New direction":
            assert any(isinstance(p, pa.ToolReturnPart) for p in parts)
            return pa.ModelResponse(parts=[pa.TextPart(content="Changed direction.")])
        return pa.ModelResponse(
            parts=[
                pa.ToolCallPart(
                    "download_file", {"url": "https://example.org/test"}, tool_call_id="network"
                ),
                pa.ToolCallPart(
                    "python_execute", {"code": "print('not run')"}, tool_call_id="pending"
                ),
            ]
        )

    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    controls = ResearchControls(
        ws,
        make_client=lambda _, store: ModelClient(
            Router(cfg),
            store,
            factory=lambda _: FunctionModel(script),
        ),
    )
    sid = controls.new_session("Interrupt")
    controls.submit(sid, "Initial")
    await wait_for(lambda: controls.tasks[sid].permissions)
    await controls.stop(sid)
    events = controls.store.read(sid)
    assert events[-1].payload["outcome"] == "interrupted"
    assert [e.type for e in events].count("permission_decided") == 1
    assert [e.type for e in events].count("tool_call_failed") == 2
    controls.submit(sid, "New direction")
    await controls.tasks[sid].task
    assert controls.store.read(sid)[-1].payload["outcome"] == "completed"


async def test_recovery_closes_orphaned_tool_and_keeps_proposed_plan(tmp_path):
    from bioquorum.core.messages import ToolCallPart

    ws = init_project(tmp_path)
    controls = ResearchControls(ws)
    sid = controls.new_session("Interrupted")
    orphan = controls.store.append(
        ev.TurnRequested(question="Count"), session_id=sid, actor=Actor.USER
    )
    controls.store.append(ev.TurnStarted(turn_id=orphan.id), session_id=sid, actor=Actor.SYSTEM)
    controls.store.append(
        ev.AssistantMessage(
            message=Message(
                role=MessageRole.ASSISTANT,
                parts=[ToolCallPart(call_id="orphan", name="python_execute", args={})],
            )
        ),
        session_id=sid,
        actor=Actor.AGENT,
    )
    other = controls.new_session("Pending")
    plan = controls.submit(other, "Compare", steps=["Find evidence"])
    controls.store.append(
        ev.ErrorOccurred(where="other operation", error="unrelated"),
        session_id=other,
        actor=Actor.SYSTEM,
    )
    await controls.recover()
    await controls.recover()
    repaired = controls.store.read(sid)
    assert [e.payload["call_id"] for e in repaired if e.type == "tool_call_failed"] == ["orphan"]
    assert [e.payload["outcome"] for e in repaired if e.type == "turn_finished"] == ["interrupted"]
    pending = controls.pending(controls.store.read(other))
    assert pending and pending[0].id == plan.id


@pytest.mark.parametrize("grant", [True, False])
async def test_deviation_requires_a_separate_one_time_decision(tmp_path, grant):
    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel

    from bioquorum.core.enums import Classification
    from bioquorum.models import ModelClient, ModelsConfig, Router

    cfg = ModelsConfig.from_dict(
        {
            "providers": {"deepseek": {}},
            "roles": {"worker": "deepseek:worker", "reviewer": "deepseek:reviewer"},
        }
    )

    def script(messages, info):
        parts = [p for message in messages for p in message.parts]
        system = next(p.content for p in parts if isinstance(p, pa.SystemPromptPart))
        if "split a research assistant" in system:
            return pa.ModelResponse(parts=[pa.TextPart(content='{"claims": []}')])
        if any(isinstance(p, pa.ToolReturnPart) for p in parts):
            return pa.ModelResponse(parts=[pa.TextPart(content="The result is recorded.")])
        return pa.ModelResponse(
            parts=[
                pa.ToolCallPart(
                    "request_plan_deviation",
                    {
                        "change": "Compare medians instead of means",
                        "reason": "The sample is skewed",
                    },
                    tool_call_id="deviation",
                ),
            ]
        )

    controls = ResearchControls(
        init_project(tmp_path, classification=Classification.PUBLIC),
        make_client=lambda _, store: ModelClient(
            Router(cfg), store, factory=lambda _: FunctionModel(script)
        ),
    )
    sid = controls.new_session("Holdout control")
    turn = controls.submit(sid, "Summarize a skewed measurement", steps=["Estimate the mean"])
    assert not controls.tasks
    await controls.decide_plan(sid, turn.id, approve=True)
    await wait_for(lambda: controls.tasks[sid].permissions)
    events = controls.store.read(sid)
    req = next(p for e in events if isinstance(p := e.parsed(), ev.PermissionRequested))
    assert "The sample is skewed" in req.target
    assert not any(e.type == "plan_deviation" for e in events)
    controls.decide_permission(sid, req.request_id, grant)
    await controls.tasks[sid].task
    events = controls.store.read(sid)
    assert [e.payload["granted"] for e in events if e.type == "permission_decided"] == [grant]
    assert [e.payload["scope"] for e in events if e.type == "permission_decided"] == [
        "once" if grant else None
    ]
    assert len([e for e in events if e.type == "plan_deviation"]) == int(grant)


async def test_stop_running_kernel_closes_run_and_tool(tmp_path):
    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel

    from bioquorum.core.enums import Classification
    from bioquorum.models import ModelClient, ModelsConfig, Router
    from bioquorum.runtime import FakeKernel, Script

    cfg = ModelsConfig.from_dict(
        {
            "providers": {"deepseek": {}},
            "roles": {"worker": "deepseek:worker", "reviewer": "deepseek:reviewer"},
        }
    )
    result = pa.ModelResponse(
        parts=[
            pa.ToolCallPart("python_execute", {"code": "print('waiting')"}, tool_call_id="kernel"),
        ]
    )
    kernel = FakeKernel().queue(Script(hang=True))

    async def factory(_):
        return kernel

    controls = ResearchControls(
        init_project(tmp_path, classification=Classification.PUBLIC),
        make_client=lambda _, store: ModelClient(
            Router(cfg),
            store,
            factory=lambda _: FunctionModel(lambda *_: result),
        ),
        kernel_factory=factory,
    )
    sid = controls.new_session("Stop a calculation")
    controls.submit(sid, "Run a calculation")
    await wait_for(lambda: kernel.executed)
    await controls.stop(sid)
    event_types = [e.type for e in controls.store.read(sid)]
    assert event_types[-3:] == ["run_cancelled", "tool_call_failed", "turn_finished"]
    assert kernel.closed


async def test_session_search_rename_archive_and_rebuild(tmp_path):
    from bioquorum.application.controls import ConflictError
    from bioquorum.storage.rebuild import rebuild

    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Initial")
    controls.store.append(
        ev.UserMessage(message=Message.user("Old-style question")), session_id=sid, actor=Actor.USER
    )
    turn = controls.submit(sid, "Measure response", steps=["Count"])
    with pytest.raises(ConflictError):
        controls.archive(sid)
    await controls.decide_plan(sid, turn.id, approve=False)
    controls.rename(sid, "Revised")
    child = controls.fork(sid, "Alternative")
    for query in ("OLD-STYLE", "measure RESPONSE"):
        assert {r["id"] for r in controls.sessions(query)} == {sid, child}
    assert [r["id"] for r in controls.sessions("revised")] == [sid]
    controls.archive(sid)
    controls.archive(sid)
    rebuild(controls.store.db)
    assert [r["id"] for r in controls.sessions()] == [child]
    assert [r["id"] for r in controls.archived_sessions()] == [sid]
    assert [r["id"] for r in controls.archived_sessions("revised")] == [sid]
    assert [e.type for e in controls.require_session(sid)].count("session_archived") == 1
    with pytest.raises(ConflictError):
        controls.submit(sid, "Late edit")
    controls.unarchive(sid)
    controls.unarchive(sid)
    rebuild(controls.store.db)
    assert {r["id"] for r in controls.sessions()} == {sid, child}
    assert controls.archived_sessions() == []
    assert [e.type for e in controls.require_session(sid)].count("session_unarchived") == 1
    controls.rename(sid, "Restored")
    controls.archive(sid)
    rebuild(controls.store.db)
    assert [r["id"] for r in controls.sessions()] == [child]
    assert [r["id"] for r in controls.archived_sessions()] == [sid]


async def test_turn_model_selection_survives_a_pending_plan_and_rejects_disallowed(tmp_path):
    from bioquorum.core.enums import Classification

    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    ws.config = {
        "providers": {"openai": {}, "deepseek": {"allowed_classifications": ["internal"]}},
        "roles": {"worker": "openai:first", "reviewer": "openai:review"},
        "models": {"openai:alternate": {}, "deepseek:restricted": {}},
    }
    controls = ResearchControls(ws)
    sid = controls.new_session("Control")
    options = controls.worker_models()
    assert {item["spec"]: item["allowed"] for item in options} == {
        "openai:first": True,
        "openai:review": True,
        "openai:alternate": True,
        "deepseek:restricted": False,
    }
    before = controls.store.count()
    for invalid in ("deepseek:restricted", "openai:unlisted"):
        with pytest.raises(ValueError):
            controls.submit(sid, "Question", worker_model=invalid)
    assert controls.store.count() == before
    turn = controls.submit(sid, "Question", steps=["Check"], worker_model="openai:alternate")
    restored = ResearchControls(ws)
    pending = restored.pending(restored.require_session(sid))
    assert pending and pending[0].id == turn.id
    assert pending[0].payload["worker_model"] == "openai:alternate"
    old = ev.Event.build(
        ev.TurnRequested(question="Original"), session_id=sid, seq=0, actor=Actor.USER
    )
    parsed = old.model_copy(
        update={"schema_version": 1, "payload": {"question": "Original"}}
    ).parsed()
    assert isinstance(parsed, ev.TurnRequested) and parsed.worker_model is None


async def test_selected_worker_receives_only_its_own_familys_thinking(tmp_path):
    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel

    from bioquorum.application import record
    from bioquorum.core.enums import Classification, ModelRole
    from bioquorum.models import ModelClient, Router

    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    ws.config = {
        "providers": {"openai": {}, "deepseek": {}},
        "roles": {"worker": "openai:a", "reviewer": "openai:review"},
        "models": {"deepseek:b": {}},
    }
    seen = []

    def factory(route):
        def respond(messages, info):
            if route.role is ModelRole.REVIEWER:
                return pa.ModelResponse(parts=[pa.TextPart(content='{"claims": []}')])
            previous = [
                p.content for m in messages for p in m.parts if isinstance(p, pa.ThinkingPart)
            ]
            seen.append((route.family, previous))
            return pa.ModelResponse(
                parts=[
                    pa.ThinkingPart(content=route.family + " test reasoning"),
                    pa.TextPart(content="Saved."),
                ]
            )

        return FunctionModel(respond)

    def client(ws, store):
        return ModelClient(Router(ws.models_config()), store, factory=factory)

    controls = ResearchControls(ws, make_client=client)
    sid = controls.new_session("Families")
    for spec in ("openai:a", "deepseek:b", "openai:a"):
        controls.submit(sid, "Reply briefly", worker_model=spec)
        await controls.tasks[sid].task
    assert seen == [("openai", []), ("deepseek", []), ("openai", ["openai test reasoning"])]
    assert [a["model"] for a in record.snapshot(controls, sid)["answers"]] == [
        "openai:a",
        "deepseek:b",
        "openai:a",
    ]


async def test_workbench_reuses_session_kernels_until_close(tmp_path):
    from bioquorum.application import demo
    from bioquorum.runtime import FakeKernel, KernelManager

    c = demo.make_demo(tmp_path)
    sid = c.new_session("Persistent")
    made = []

    async def factory(language):
        kernel = FakeKernel(language=language)
        made.append(kernel)
        return kernel

    for _ in range(2):
        manager = await c.session_kernels.acquire(sid, "same configuration", KernelManager(factory))
        for language in ("python", "r"):
            await manager.get(sid, language)
    assert len(made) == 2 and not any(k.closed for k in made)
    await c.session_kernels.acquire(sid, "changed environment", KernelManager(factory))
    assert all(k.closed for k in made)
    await c.close()


async def test_bilingual_kernels_survive_two_completed_workbench_turns(tmp_path):
    import asyncio

    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel

    from bioquorum.core.enums import Classification, ModelRole
    from bioquorum.models import ModelClient, ModelsConfig, Router
    from bioquorum.runtime import FakeKernel, Script

    cfg = ModelsConfig.from_dict(
        {"providers": {"openai": {}}, "roles": {"worker": "openai:w", "reviewer": "openai:r"}}
    )
    launched = []

    async def kernel_factory(language):
        kernel = FakeKernel(language=language).queue(Script(), Script())
        launched.append(kernel)
        return kernel

    def make_client(ws, store):
        number = 1 + sum(e.type == "turn_finished" for e in store.read(sid))
        code = "x = 4" if number == 1 else "print(x)"
        calls = iter(("python_execute", "r_execute"))

        def respond(route):
            def script(*_):
                if route.role is ModelRole.REVIEWER:
                    return pa.ModelResponse(parts=[pa.TextPart(content='{"claims": []}')])
                name = next(calls, None)
                if name:
                    part = pa.ToolCallPart(name, {"code": code}, tool_call_id=f"{name}-{number}")
                    return pa.ModelResponse(parts=[part])
                return pa.ModelResponse(parts=[pa.TextPart(content="Done.")])

            return FunctionModel(script)

        return ModelClient(Router(cfg), store, factory=respond)

    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    ws.config["kernel"] = {"pixi": True}
    c = ResearchControls(ws, make_client=make_client, kernel_factory=kernel_factory)
    sid = c.new_session("Reuse both kernels")
    try:
        for question in ("Set x in each language.", "Read x in both kernels."):
            c.submit(sid, question)
            await asyncio.wait_for(c.tasks[sid].task, timeout=5)
            outcome = c.store.read(sid)[-1].payload
            assert outcome["outcome"] == "completed", outcome["error"]
        starts = [e.payload for e in c.store.read(sid) if e.type == "run_started"]
        assert [r["language"] for r in starts] == ["python", "r"] * 2
        assert [r["kernel_id"] for r in starts] == [k.kernel_id for k in launched] * 2
        assert all(k.executed == ["x = 4", "print(x)"] and not k.closed for k in launched)
    finally:
        await c.close()
    assert all(k.closed for k in launched)


async def test_project_task_list_tracks_latest_plan_decision(tmp_path):
    from bioquorum.application.tasks import task_list

    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Evidence")
    turn = controls.submit(sid, "Compare", steps=["Review sources"])
    from bioquorum.application.tasks import inbox

    assert [(i["id"], i["kind"]) for i in inbox(controls)] == [(turn.id, "Plan approval")]
    assert task_list(controls)[0]["status"] == "awaiting plan"
    await controls.decide_plan(sid, turn.id, approve=False)
    assert task_list(controls)[0]["status"] == "declined"
    assert not inbox(controls)


async def test_crashed_tool_requires_check_before_resume(tmp_path):
    from bioquorum.core.enums import PermissionClass

    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Check execution")
    store = controls.store
    turn = store.append(
        ev.TurnRequested(question="Record the result"), session_id=sid, actor=Actor.USER
    )
    store.append(ev.TurnStarted(turn_id=turn.id), session_id=sid, actor=Actor.SYSTEM)
    store.append(
        ev.ToolCallRequested(
            call_id="pending", tool="write_file", permission=PermissionClass.WRITE_FS
        ),
        session_id=sid,
        actor=Actor.AGENT,
    )
    await controls.recover()
    from bioquorum.application.controls import ConflictError
    from bioquorum.application.tasks import inbox

    assert [item["kind"] for item in inbox(controls)] == ["Interrupted research"]
    with pytest.raises(ConflictError, match="Verify"):
        controls.resume(sid, turn.id)
    controls.resume(sid, turn.id, ["pending"])
    await controls.stop(sid)
    assert len(store.read(sid, types=["tool_call_requested"])) == 1
    assert store.read(sid, types=["turn_resumed"])[0].payload["checked_calls"] == ["pending"]
    from bioquorum.application.recovery import checkpoint

    boundary = checkpoint(store.read(sid))
    assert boundary is not None and not boundary.uncertain


async def test_inbox_uses_recorded_clarification_lifecycle(tmp_path):
    from bioquorum.application.tasks import inbox

    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Clarification")
    event = controls.store.append(
        ev.ClarificationRequested(question="Which cohort?", assumption="All donors"),
        session_id=sid,
        actor=Actor.AGENT,
    )
    assert [(item["kind"], item["id"]) for item in inbox(controls)] == [("Question", event.id)]
    controls.store.append(
        ev.ClarificationAnswered(request_id=event.id, turn_id="followup"),
        session_id=sid,
        actor=Actor.USER,
    )
    assert not inbox(controls)


async def test_task_list_shows_each_child_and_its_own_usage(tmp_path):
    from bioquorum.application.tasks import task_list

    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Compare records")
    store = controls.store
    turn = store.append(ev.TurnRequested(question="Read A and B"), session_id=sid, actor=Actor.USER)
    store.append_chain(
        [
            ev.TurnStarted(turn_id=turn.id),
            ev.SubtaskStarted(task_id="a", parent_call_id="batch", question="Read A"),
            ev.SubtaskStarted(
                task_id="b", parent_call_id="batch", question="Read B", specialist="archive"
            ),
            ev.SubtaskFinished(
                task_id="b",
                parent_call_id="batch",
                outcome="inconclusive",
                reason="No matching source",
                input_tokens=10,
                output_tokens=2,
                model_calls=1,
            ),
        ],
        session_id=sid,
        actor=Actor.AGENT,
    )
    (row,) = task_list(controls)
    a, b = row["children"]
    assert (a["question"], a["status"]) == ("Read A", "running")
    assert (b["question"], b["specialist"], b["status"]) == ("Read B", "archive", "inconclusive")
    assert b["input_tokens"] + b["output_tokens"] == 12
    assert b["model_calls"] == 1 and b["priced_calls"] == 0


async def test_task_list_clears_stale_permission_wait_on_resume(tmp_path):
    from bioquorum.application.tasks import task_list
    from bioquorum.core.enums import PermissionClass

    controls = ResearchControls(init_project(tmp_path))
    sid = controls.new_session("Resume permission")
    store = controls.store
    turn = store.append(ev.TurnRequested(question="Fetch data"), session_id=sid, actor=Actor.USER)
    store.append_chain(
        [
            ev.TurnStarted(turn_id=turn.id),
            ev.PermissionRequested(
                request_id="req1",
                permission=PermissionClass.NETWORK,
                target="example.org",
                reason="download_file",
            ),
            ev.TurnFinished(turn_id=turn.id, outcome="interrupted"),
            ev.TurnResumed(turn_id=turn.id),
            ev.SubtaskStarted(task_id="child1", parent_call_id="c1", question="Check"),
        ],
        session_id=sid,
        actor=Actor.SYSTEM,
    )
    (row,) = task_list(controls)
    assert row["status"] == "running"


async def test_full_mode_explicit_worker_cannot_bypass_disclosure_and_denial_is_audited(tmp_path):
    from bioquorum.core.enums import Classification

    ws = init_project(tmp_path, classification=Classification.CONFIDENTIAL)
    ws.config = {
        "providers": {
            "openai": {
                "base_url": "https://example.test/v1",
                "allowed_classifications": ["confidential"],
            }
        },
        "roles": {"worker": "openai:chosen"},
    }
    controls = ResearchControls(ws)
    sid = controls.new_session("Study")
    with pytest.raises(ValueError):
        controls.submit(sid, "Question", worker_model="openai:chosen", permission_mode="full")
    errors = controls.store.read(sid, types=["error"])
    assert len(errors) == 1 and errors[0].payload["policy_violation"] is True
    assert not controls.store.read(sid, types=["turn_requested", "model_call_started"])
