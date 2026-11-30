import pytest

from bioquorum.application.controls import ResearchControls
from bioquorum.application.hypothesis_suggestion import SuggestRequest, suggest
from bioquorum.application.workspace import WorkspaceError, init_project
from bioquorum.core.enums import Classification


@pytest.mark.anyio
async def test_assistance_off_does_not_call_model(tmp_path):
    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    controls = ResearchControls(ws, make_client=lambda *_: pytest.fail("Unexpected model call"))
    request = SuggestRequest(question="Compare causes", cutoff="cut", evidence_ids=["obs"])
    with pytest.raises(ValueError, match="disabled"):
        await suggest(controls, "program-id", request)
    ws.config["agent"] = {"hypothesis_assistance": "yes"}
    with pytest.raises(WorkspaceError):
        ws.agent_options()


@pytest.mark.anyio
async def test_frozen_model_draft_and_retry_through_http(tmp_path):
    import asyncio
    import json

    import httpx2
    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel
    from tests.unit.agent.test_hypothesis_assistance import reply
    from tests.unit.application.test_materials import upload

    from bioquorum.application import hypotheses, materials, programs
    from bioquorum.application.usage import report
    from bioquorum.models import ModelClient, Router
    from bioquorum.server.app import create_app

    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    ws.config = {
        "agent": {"hypothesis_assistance": True, "budget_usd": 0.1},
        "providers": {"openai": {}},
        "roles": {"worker": "openai:test"},
        "models": {
            "openai:test": {
                "input_usd_per_million": 2,
                "output_usd_per_million": 5,
                "context_window": 10000,
            }
        },
    }
    sent = []

    def answer(messages, info):
        assert info.model_settings.get("max_retries") == 0
        assert info.model_settings.get("max_tokens") == 1800
        sent.append(" ".join(str(m.parts) for m in messages))
        data = reply()
        for candidate in data["hypotheses"]:
            candidate["support"] = [mid]
        return pa.ModelResponse(parts=[pa.TextPart(content=json.dumps(data))])

    controls = ResearchControls(
        ws,
        make_client=lambda ws, store: ModelClient(
            Router(ws.models_config()), store, factory=lambda _: FunctionModel(answer)
        ),
    )
    pid = (await programs.create(controls, "Check repeat"))["id"]
    sid = await programs.new_session(controls, pid, "Run")
    mid = (
        await materials.register(
            controls, pid, await upload(controls, sid, b"A"), "experimental_data", "INITIAL"
        )
    )["id"]
    cutoff = hypotheses.index(controls, pid)["cutoff"]
    later = (
        await materials.supersede(
            controls, pid, mid, await upload(controls, sid, b"B"), "LATER_SECRETED", "repeat"
        )
    )["id"]
    base = "/api/programs/" + pid + "/hypotheses/suggest"
    host = "127.0.0.1:8181"
    url = "http://" + host
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(controls, host)),
        base_url=url,
        headers={"Origin": url},
    ) as browser:
        body = {"question": "Compare causes", "cutoff": cutoff, "evidence_ids": [mid]}
        bad = await browser.post(base, json={**body, "evidence_ids": [later]})
        assert not bad.is_success and not sent
        first, second = await asyncio.gather(
            browser.post(base, json=body), browser.post(base, json=body)
        )
        assert first.is_success, first.text
        assert second.json() == first.json()
        assert len(sent) == 1 and "LATER_SECRETED" not in sent[0]
        assert first.json()["model"] == "openai:test"
        assert first.json()["model_call_id"] and first.json()["suggestion_call_id"]
        assert report(ws, controls.store, sid)["project"]["total"]["calls"] == 1
        assert not hypotheses.index(controls, pid)["records"]
        ws.config["agent"]["budget_usd"] = 0.00001
        blocked = await browser.post(base, json={**body, "question": "Other causes?"})
        assert not blocked.is_success and len(sent) == 1
        ws.config["agent"]["budget_usd"] = 0.1
        body["cutoff"] = hypotheses.index(controls, pid)["cutoff"]
        reply2 = await browser.post(base, json=body)
        assert reply2.is_success, reply2.text
        draft = reply2.json()
        saved = await browser.post(
            base.removesuffix("/suggest"),
            json={
                "question": body["question"],
                "cutoff": body["cutoff"],
                "suggestion_call_id": draft["suggestion_call_id"],
                **draft["suggestion"],
            },
        )
        assert saved.is_success, saved.text
        series = saved.json()
        assert series["history"][0]["suggestion_call_id"] == draft["suggestion_call_id"]
        rev_material = await materials.supersede(
            controls, pid, later, await upload(controls, sid, b"C"), "ACTUAL_REVEAL", "reread"
        )
        revision = {
            **body,
            "hypothesis_id": series["id"],
            "prior_revision": series["history"][0]["id"],
            "evidence_ids": [rev_material["id"]],
            "cutoff": hypotheses.index(controls, pid)["cutoff"],
        }
        new_draft = await browser.post(base, json=revision)
        assert new_draft.is_success, new_draft.text
        assert "ACTUAL_REVEAL" in sent[-1]
        assert len(hypotheses.index(controls, pid)["records"][0]["history"]) == 1


def test_frozen_profiles_omit_new_switch_and_custom_can_enable(tmp_path):
    from bioquorum.application.workspace import profile_settings

    ws = init_project(tmp_path, classification=Classification.PUBLIC)
    for profile in ("minimal", "recommended"):
        assert "hypothesis_assistance" not in profile_settings(profile)
        ws.config = {"profile": {"name": profile}}
        assert not ws.agent_options().hypothesis_assistance
    ws.config = {"profile": {"name": "custom"}, "agent": {"hypothesis_assistance": True}}
    assert ws.agent_options().hypothesis_assistance
