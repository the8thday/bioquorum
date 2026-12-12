"""A finding may change a ranking only after the earlier prediction is recorded."""

import json
from zipfile import ZipFile

import pytest
from tests.unit.application.test_materials import upload

from bioquorum.application import hypotheses, materials, program_record, programs
from bioquorum.application.controls import ResearchControls
from bioquorum.application.workspace import init_project
from bioquorum.core.enums import Classification
from bioquorum.core.hypotheses import HypothesisEdit
from bioquorum.storage.rebuild import rebuild

pytestmark = pytest.mark.anyio


def draft(cutoff: str, support: str) -> dict:
    def candidate(key):
        return dict(
            key=key,
            title=key,
            prediction="Independent measurements diverge.",
            support=[support],
            counterevidence=[],
            strongest_counterargument="One batch only.",
            missing_observation="A second batch",
            demote_if="Repeats agree.",
        )

    return dict(
        question="Which explanation should guide the repeat?",
        cutoff=cutoff,
        hypotheses=[candidate("batch"), candidate("sample")],
        reason="Initial evidence.",
        next_observation="Independent repeat",
        revealed=[],
        max_rounds=3,
    )


async def test_frozen_membership_reveal_and_export(tmp_path):
    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Study"))["id"]
    sid = await programs.new_session(c, pid, "Measured")
    before = await materials.register(
        c, pid, await upload(c, sid, b"a,b\n1,8"), "experimental_data", "r1"
    )
    first = hypotheses.index(c, pid)
    initial = draft(first["cutoff"], before["id"])
    record = await hypotheses.save(c, pid, HypothesisEdit.model_validate(initial))
    v1 = record["history"][0]
    assert v1["round"] == 1 and v1["hypotheses"][0]["rank"] == 1
    other = (await programs.create(c, "Unrelated"))["id"]
    with pytest.raises((ValueError, LookupError)):
        hypotheses.index(c, other, cutoff=first["cutoff"])
    second = await materials.supersede(
        c, pid, before["id"], await upload(c, sid, b"a,b\n1,12"), "r2", "New calibration"
    )
    assert second["id"] not in [
        r["id"] for r in hypotheses.index(c, pid, cutoff=first["cutoff"])["evidence"]
    ]
    later = dict(
        initial,
        prior_revision=v1["id"],
        cutoff=hypotheses.index(c, pid)["cutoff"],
        revealed=[second["id"]],
        hypotheses=list(reversed(initial["hypotheses"])),
        reason="Corrected sample calibration.",
    )
    with pytest.raises(ValueError):
        await hypotheses.save(
            c,
            pid,
            HypothesisEdit.model_validate(dict(later, revealed=[before["id"]])),
            record["id"],
        )
    revised = await hypotheses.save(c, pid, HypothesisEdit.model_validate(later), record["id"])
    assert revised["history"][0] == v1
    assert revised["history"][1]["hypotheses"][0]["key"] == "sample"
    with pytest.raises(ValueError):
        await hypotheses.save(c, pid, HypothesisEdit.model_validate(later), record["id"])
    rebuild(c.store.db)
    assert hypotheses.index(c, pid)["records"] == [revised]
    with ZipFile(await program_record.export(c, pid)) as archive:
        assert json.loads(archive.read("handoff.json"))["hypotheses"] == [revised]


async def test_new_member_cannot_retroactively_supply_evidence(tmp_path):
    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Study"))["id"]
    sid = c.new_session("Not attached")
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor
    from bioquorum.core.hashing import code_hash
    from bioquorum.core.refs import NamedValue

    c.store.append(
        ev.RunStarted(
            run_id="r", kernel_id="k", language="python", code="1", code_hash=code_hash("1")
        ),
        session_id=sid,
        actor=Actor.TOOL,
    )
    value = c.store.append(
        ev.RunFinished(run_id="r", run_key="key", values=[NamedValue(name="count", value=4)]),
        session_id=sid,
        actor=Actor.TOOL,
    )
    cutoff = hypotheses.index(c, pid)["cutoff"]
    await programs.attach(c, pid, sid)
    assert value.id not in {v["id"] for v in hypotheses.index(c, pid, cutoff=cutoff)["evidence"]}
    assert value.id in {v["id"] for v in hypotheses.index(c, pid)["evidence"]}
    with pytest.raises(ValueError):
        await hypotheses.save(c, pid, HypothesisEdit.model_validate(draft(cutoff, value.id)))


async def test_workbench_amendment_ties_and_stop(tmp_path):
    import httpx2

    from bioquorum.server.app import create_app

    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Study"))["id"]
    sid = await programs.new_session(c, pid, "Records")
    m = await materials.register(c, pid, await upload(c, sid, b"data"), "other", "Source")
    host = "127.0.0.1:8181"
    origin = f"http://{host}"
    transport = httpx2.ASGITransport(app=create_app(c, host))
    async with httpx2.AsyncClient(
        transport=transport, base_url=origin, headers={"Origin": origin}
    ) as client:
        url = f"/api/programs/{pid}/hypotheses"
        first = draft((await client.get(url)).json()["cutoff"], m["id"])
        first["hypotheses"] = [dict(h, rank=1) for h in first["hypotheses"]]
        response = await client.post(url, json=first)
        assert response.status_code == 201
        series = response.json()
        old = series["history"][-1]
        update = url + "/" + series["id"] + "/revise"
        new = dict(
            first,
            prior_revision=old["id"],
            cutoff=(await client.get(url)).json()["cutoff"],
            hypotheses=[*first["hypotheses"], dict(first["hypotheses"][0], key="new", rank=3)],
        )
        assert (
            await client.post(update, json=dict(new, decision_revision=m["id"]))
        ).status_code == 400
        series = (await client.post(update, json=new)).json()
        assert [h["rank"] for h in series["history"][-1]["hypotheses"]] == [1, 1, 3]
        assert (await client.post(update, json=new)).status_code == 409
        new.update(
            prior_revision=series["history"][-1]["id"],
            cutoff=(await client.get(url)).json()["cutoff"],
            stop_reason="needs_samples",
        )
        stop = (await client.post(update, json=new)).json()["history"][-1]
        assert stop["stop_reason"] == "needs_samples"
        new.update(prior_revision=stop["id"], cutoff=(await client.get(url)).json()["cutoff"])
        assert (await client.post(update, json=new)).status_code == 400
        frozen = (await client.get(url, params={"cutoff": old["id"]})).json()
        assert len(frozen["records"][0]["history"]) == 1


def test_two_writers_can_only_advance_one_branch(tmp_path):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from bioquorum.application import workspace

    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))

    async def setup():
        pid = (await programs.create(c, "Study"))["id"]
        sid = await programs.new_session(c, pid, "Records")
        mat = await materials.register(c, pid, await upload(c, sid, b"data"), "other", "Source")
        raw = draft(hypotheses.index(c, pid)["cutoff"], mat["id"])
        series = await hypotheses.save(c, pid, HypothesisEdit.model_validate(raw))
        return (
            pid,
            series,
            HypothesisEdit.model_validate(
                dict(
                    raw,
                    cutoff=hypotheses.index(c, pid)["cutoff"],
                    prior_revision=series["history"][0]["id"],
                    stop_reason="researcher",
                )
            ),
        )

    pid, series, edit = asyncio.run(setup())
    ready = Barrier(2)

    def advance(_):
        local = ResearchControls(workspace.load(tmp_path))
        ready.wait(timeout=10)
        try:
            return asyncio.run(hypotheses.save(local, pid, edit, series["id"]))["id"]
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(advance, range(2)))
    assert outcomes.count(series["id"]) == 1
    assert any("revision changed" in msg for msg in outcomes)
    assert len(hypotheses.index(c, pid)["records"][0]["history"]) == 2


async def test_reveal_method_comparison_keeps_failed_arm_and_real_source_values(tmp_path):
    from tests.unit.application.test_comparison_execution import setup_study

    from bioquorum.application import comparison_execution

    c, sid, plan, _ = setup_study(tmp_path)
    pid = (await programs.create(c, "Method review"))["id"]
    await programs.attach(c, pid, sid)
    before = hypotheses.index(c, pid)
    source = next(row["id"] for row in before["evidence"] if row["type"] == "run_finished")
    initial = draft(before["cutoff"], source)
    record = await hypotheses.save(c, pid, HypothesisEdit.model_validate(initial))
    await comparison_execution.execute(c, sid, plan.comparison_id)
    later = hypotheses.index(c, pid)
    arms = [row for row in later["evidence"] if row["type"] == "comparison_arm_finished"]
    measured, failed = (row["details"] for row in arms)
    assert (
        measured["status"] == "baseline"
        and measured["value"] == 3
        and measured["unit"] == "records"
    )
    assert measured["run_event_id"] and measured["run_session_id"] != sid
    assert failed["status"] == "failed" and failed.get("value") is None
    change = dict(
        initial,
        cutoff=later["cutoff"],
        prior_revision=record["history"][0]["id"],
        revealed=[row["id"] for row in arms],
        stop_reason="no_discriminating_observation",
    )
    r = await hypotheses.save(c, pid, HypothesisEdit.model_validate(change), record["id"])
    assert all(row["type"] != "comparison_arm_finished" for row in r["history"][0]["evidence"])


def test_rank_has_a_first_place_and_valid_gaps():
    from bioquorum.core.ids import new_id

    edit = draft(new_id(), new_id())
    initial = edit["hypotheses"]
    with pytest.raises(ValueError):
        HypothesisEdit.model_validate(dict(edit, hypotheses=[dict(h, rank=2) for h in initial]))
    all_three = [*initial, dict(initial[0], key="alternative")]
    for ranks in ([1, 1, 2], [1, 1, 3]):
        HypothesisEdit.model_validate(
            dict(edit, hypotheses=[dict(h, rank=r) for h, r in zip(all_three, ranks, strict=True)])
        )
    with pytest.raises(ValueError):
        HypothesisEdit.model_validate(
            dict(
                edit,
                hypotheses=[dict(h, rank=r) for h, r in zip(all_three, [1, 3, 3], strict=True)],
            )
        )


async def test_claim_cannot_resolve_a_quote_from_after_its_answer(tmp_path):
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor, ClaimKind, PermissionClass
    from bioquorum.core.messages import Message, TextPart, ToolResultPart
    from bioquorum.core.refs import QuoteRef

    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Review"))["id"]
    sid = await programs.new_session(c, pid, "Read")
    quote = "Result still under embargo."
    answer = c.store.append(
        ev.AssistantMessage(message=Message.assistant("Initial interpretation.")),
        session_id=sid,
        actor=Actor.AGENT,
    )
    claim = c.store.append(
        ev.ClaimExtracted(
            claim_id="historical",
            source_event_id=answer.id,
            text=f'Observed [@s1 "{quote}"]',
            kind=ClaimKind.CITATION,
            refs=[QuoteRef(source="s1", call_id="new", quote=quote)],
        ),
        session_id=sid,
        actor=Actor.REVIEWER,
    )
    c.store.append_chain(
        [
            ev.ToolCallRequested(
                call_id="new", tool="search_papers", permission=PermissionClass.CONNECTOR
            ),
            ev.ToolCallFinished(
                call_id="new",
                tool="search_papers",
                result=ToolResultPart(call_id="new", content=[TextPart(text=quote)]),
            ),
        ],
        session_id=sid,
        actor=Actor.TOOL,
    )
    for cutoff in (None, claim.id):
        record = next(
            x for x in hypotheses.index(c, pid, cutoff=cutoff)["evidence"] if x["id"] == claim.id
        )
        assert record["details"]["unresolved_bindings"]
        assert quote not in json.dumps(record)


async def test_missing_explanation_cannot_silently_import_a_later_observation(tmp_path):
    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Study"))["id"]
    sid = await programs.new_session(c, pid, "Records")
    m = await materials.register(c, pid, await upload(c, sid, b"a"), "other", "Baseline")
    initial = draft(hypotheses.index(c, pid)["cutoff"], m["id"])
    record = await hypotheses.save(c, pid, HypothesisEdit.model_validate(initial))
    new = await materials.register(c, pid, await upload(c, sid, b"b"), "other", "New result")
    added = dict(initial["hypotheses"][0], key="omitted", support=[new["id"]])
    edit = dict(
        initial,
        cutoff=hypotheses.index(c, pid)["cutoff"],
        prior_revision=record["history"][0]["id"],
        hypotheses=[*initial["hypotheses"], added],
    )
    with pytest.raises(ValueError, match="reveal"):
        await hypotheses.save(c, pid, HypothesisEdit.model_validate(edit), record["id"])
    unblinded = await hypotheses.save(
        c, pid, HypothesisEdit.model_validate(dict(edit, revealed=[new["id"]])), record["id"]
    )
    assert unblinded["history"][-1]["revealed"] == [new["id"]]


async def test_stop_after_withdrawal_accepts_workbench_sort_but_not_rewrites(tmp_path):
    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Study"))["id"]
    sid = await programs.new_session(c, pid, "Observations")
    m = await materials.register(c, pid, await upload(c, sid, b"a"), "other", "First")
    initial = draft(hypotheses.index(c, pid)["cutoff"], m["id"])
    a, b = initial["hypotheses"]
    initial["hypotheses"].append(dict(b, key="third"))
    first = await hypotheses.save(c, pid, HypothesisEdit.model_validate(initial))
    new = await materials.register(c, pid, await upload(c, sid, b"b"), "other", "Second")
    revealed = dict(
        initial,
        prior_revision=first["history"][-1]["id"],
        revealed=[new["id"]],
        cutoff=hypotheses.index(c, pid)["cutoff"],
        hypotheses=[dict(a, status="withdrawn"), b, initial["hypotheses"][2]],
    )
    second = await hypotheses.save(c, pid, HypothesisEdit.model_validate(revealed), first["id"])
    version = second["history"][-1]
    withdrawn, one, two = version["hypotheses"]
    assert [h["rank"] for h in version["hypotheses"]] == [None, 1, 2]
    stop = dict(
        initial,
        cutoff=hypotheses.index(c, pid)["cutoff"],
        prior_revision=version["id"],
        stop_reason="needs_samples",
        hypotheses=[one, two, withdrawn],
    )
    for altered in (
        [one, two, dict(withdrawn, prediction="Rewritten")],
        [dict(two, rank=1), dict(one, rank=2), withdrawn],
        [one, dict(two, rank=1), withdrawn],
        [one, two, dict(withdrawn, status="active", rank=3)],
    ):
        with pytest.raises(ValueError, match="newly revealed"):
            await hypotheses.save(
                c, pid, HypothesisEdit.model_validate(dict(stop, hypotheses=altered)), first["id"]
            )
    final = await hypotheses.save(c, pid, HypothesisEdit.model_validate(stop), first["id"])
    assert final["history"][-1]["stop_reason"] == "needs_samples"
    assert final["history"][:-1] == second["history"]
    rebuild(c.store.db)
    assert hypotheses.index(c, pid)["records"] == [final]


async def test_handoff_links_to_scoped_comparison_events_without_importing_child_history(tmp_path):
    from tests.unit.application.test_comparison_execution import KernelFixture, setup_study

    from bioquorum.application import comparison_execution
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor
    from bioquorum.core.ids import new_id
    from bioquorum.core.refs import NamedValue
    from bioquorum.runtime import Script
    from bioquorum.runtime.values import value_output

    async def factory(_):
        return (
            KernelFixture()
            .on("cut = 2", Script.fail("ValueError", "no samples"))
            .on(
                "cut = 1",
                Script(
                    outputs=[
                        value_output("n", 3, unit="records"),
                        value_output("unrelated_metric", 26),
                    ]
                ),
            )
        )

    c, sid, plan, _ = setup_study(tmp_path)
    c.kernel_factory = factory
    pid = (await programs.create(c, "Study"))["id"]
    other = (await programs.create(c, "Separate study"))["id"]
    await programs.attach(c, pid, sid)
    await comparison_execution.execute(c, sid, plan.comparison_id)
    before = hypotheses.index(c, pid)
    arm, failed = [s for s in before["evidence"] if s["type"] == "comparison_arm_finished"]
    link = arm["details"]
    assert link["value"] == 3 and link["unit"] == "records"
    child = link["run_session_id"]
    setup = c.store.read(child, types=["run_finished"])[0]
    assert setup.id != link["run_event_id"]
    unrelated = c.store.append(
        plan.source.model_copy(update={"run_id": new_id(), "kernel_id": new_id()}),
        actor=Actor.TOOL,
        session_id=child,
    )
    late = c.store.append(
        ev.RunFinished(
            run_id=unrelated.payload["run_id"],
            run_key="late",
            values=[NamedValue(name="unrelated_later_observation", value=99)],
        ),
        actor=Actor.TOOL,
        session_id=child,
    )
    ranking = draft(before["cutoff"], arm["id"])
    ranking["hypotheses"][1]["counterevidence"] = [failed["id"]]
    await hypotheses.save(c, pid, HypothesisEdit.model_validate(ranking))
    with ZipFile(await program_record.export(c, pid)) as archive:
        assert f"sessions/{child}.zip" not in archive.namelist()
        raw = archive.read("records.json")
        assert b"unrelated_later_observation" not in raw
        assert b"unrelated_metric" not in raw
        records = json.loads(raw)
        by_id = {entry["id"]: entry for entry in records}
        assert len(records) == len(by_id)
        assert json.loads(archive.read("handoff.json"))["hypotheses"][0]["history"][0]["evidence"]
    for event_id in (arm["id"], failed["id"], link["plan_event_id"], link["run_event_id"]):
        assert event_id in by_id
        assert program_record.record(c, pid, event_id) == by_id[event_id]
        with pytest.raises(LookupError):
            program_record.record(c, other, event_id)
    assert by_id[link["plan_event_id"]]["details"]["spec"]["metric"] == "n"
    assert by_id[link["run_event_id"]]["details"]["values"][0]["value"] == 3
    assert by_id[failed["id"]]["details"]["error"]
    for entry in (setup, unrelated, late):
        assert entry.id not in by_id
        with pytest.raises(LookupError):
            program_record.record(c, pid, entry.id)


async def test_cited_comparison_variant_includes_its_frozen_baseline_once(tmp_path):
    from tests.unit.application.test_comparison_execution import KernelFixture, setup_study

    from bioquorum.application import comparison_execution
    from bioquorum.runtime import Script
    from bioquorum.runtime.values import value_output

    async def factory(_):
        kernel = KernelFixture()
        for cutoff in (1, 2):
            kernel.on(
                f"cut = {cutoff}", Script(outputs=[value_output("n", 4 - cutoff, unit="records")])
            )
        return kernel

    c, sid, plan, _ = setup_study(tmp_path)
    c.kernel_factory = factory
    pid = (await programs.create(c, "Observer"))["id"]
    await programs.attach(c, pid, sid)
    await comparison_execution.execute(c, sid, plan.comparison_id)
    current = hypotheses.index(c, pid)
    base, variant = [s for s in current["evidence"] if s["type"] == "comparison_arm_finished"]
    assert variant["details"]["status"] == "stable"
    edit = draft(current["cutoff"], variant["id"])
    await hypotheses.save(c, pid, HypothesisEdit.model_validate(edit))
    for joined in (False, True):
        if joined:
            await programs.attach(c, pid, base["details"]["run_session_id"])
        with ZipFile(await program_record.export(c, pid)) as archive:
            refs = [item["id"] for item in json.loads(archive.read("records.json"))]
            for row in [base, variant]:
                assert refs.count(row["details"]["run_event_id"]) == 1
