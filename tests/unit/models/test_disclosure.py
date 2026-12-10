"""The user's project grant governs every role, fallback and transport retry."""

import httpx2
import pytest
from pydantic_ai import messages as pa
from pydantic_ai.models.function import FunctionModel

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, ModelRole
from bioquorum.core.messages import Message
from bioquorum.models import (
    ModelClient,
    ModelsConfig,
    ModelUnavailableError,
    ProviderConfig,
    Router,
)
from bioquorum.policy import PolicyViolation
from bioquorum.storage.rebuild import snapshot

LEVEL = Classification.CONFIDENTIAL


def models():
    def remote(host):
        return {
            "kind": "openai-compatible",
            "base_url": f"https://{host}/v1",
            "api_key": "none",
            "allowed_classifications": ["public", "internal", "confidential"],
        }

    return ModelsConfig.from_dict(
        {
            "providers": {
                "first": remote("first.test"),
                "second": remote("second.test"),
                "local": {**remote("localhost"), "base_url": "http://127.0.0.2:8000/v1"},
            },
            "roles": {"worker": ["first:m", "second:m"]},
        }
    )


def project(store, pid, sid):
    store.append(
        ev.ProjectCreated(project_id=pid, name=pid, root_dir=".", classification=LEVEL),
        session_id=None,
        actor=Actor.USER,
    )
    store.append(ev.SessionCreated(project_id=pid, title="Study"), session_id=sid, actor=Actor.USER)


def consent(store, provider="first", *, project_id="P", revoke=False):
    kind = ev.ModelDisclosureRevoked if revoke else ev.ModelDisclosureConsented
    prior = [
        e
        for e in store.read(None, types=["model_disclosure_consented", "model_disclosure_revoked"])
        if e.payload["project_id"] == project_id and e.payload["provider"] == provider
    ]
    return store.append(
        kind(
            project_id=project_id,
            provider=provider,
            endpoint_host=provider + ".test",
            prior_revision=prior[-1].id if prior else None,
            classification=LEVEL,
        ),
        session_id=None,
        actor=Actor.USER,
    )


async def run(client, role=ModelRole.WORKER, **options):
    return await client.complete(
        role, [Message.user("Study")], session_id="S", classification=LEVEL, **options
    )


def test_openai_approval_host_is_the_effective_inference_host(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://lab.example/v1")
    cfg = ProviderConfig.from_dict("openai", {})
    assert cfg.endpoint_host == "lab.example"
    monkeypatch.setenv("OPENAI_BASE_URL", "https://replacement.example/v1")
    assert cfg.inference_url == "https://lab.example/v1"
    assert ProviderConfig.from_dict("chatgpt", {}).endpoint_host == "api.openai.com"


def test_loopback_covers_address_range_and_never_trusts_remote_names():
    cfg = models()
    assert cfg.providers["local"].is_local
    assert not cfg.providers["local"].requires_disclosure(LEVEL)
    assert cfg.providers["first"].requires_disclosure(LEVEL)
    assert not Router(cfg).worker_options(LEVEL)["first:m"]


@pytest.mark.anyio
@pytest.mark.parametrize("role", list(ModelRole))
async def test_one_project_grant_applies_to_each_role_and_audits_actual_attempt(store, role):
    project(store, "P", "S")
    grant = consent(store)
    cfg = models()
    client = ModelClient(
        Router.for_project(cfg, store, "P"),
        store,
        factory=lambda _: FunctionModel(lambda *_: pa.ModelResponse(parts=[pa.TextPart("ok")])),
    )
    for pinned in (
        client,
        client.with_worker("first:m", LEVEL),
        client.for_evaluation("first:m", LEVEL),
    ):
        assert (await run(pinned, role)).route.provider.name == "first"
    calls = store.read("S", types=["model_call_started"])
    assert [call.payload["disclosure_consent_id"] for call in calls] == [grant.id] * 3
    audits = [
        r for r in snapshot(store.db)["audit_entries"] if r["action"] == "model_disclosure_call"
    ]
    assert len(audits) == 3 and all(grant.id in str(row) for row in audits)
    consent(store, revoke=True)
    with pytest.raises(PolicyViolation):
        await run(client, role)
    assert store.read("S")[-1].payload["policy_violation"]


@pytest.mark.anyio
async def test_foreign_project_cannot_lend_its_grant_to_session(store):
    project(store, "P", "S")
    project(store, "Q", "T")
    consent(store, project_id="Q")
    sent = []

    def unexpected(route):
        sent.append(route)
        raise AssertionError("Unexpected provider dispatch")

    client = ModelClient(Router.for_project(models(), store, "Q"), store, factory=unexpected)
    with pytest.raises(PolicyViolation):
        await run(client, project_id="Q")
    assert sent == [] and not store.read("S", types=["model_call_started"])


@pytest.mark.anyio
async def test_fallback_rechecks_revocation_before_using_next_provider(store):
    project(store, "P", "S")
    consent(store)
    consent(store, "second")
    seen = []

    def build(route):
        seen.append(route.provider.name)
        consent(store, "second", revoke=True)
        raise RuntimeError("primary failed")

    client = ModelClient(Router.for_project(models(), store, "P"), store, factory=build)
    with pytest.raises((ModelUnavailableError, PolicyViolation)):
        await run(client)
    assert seen == ["first"]
    assert not store.read("S", types=["model_route_fallback"])


@pytest.mark.anyio
@pytest.mark.parametrize("status", [307, 503])
async def test_redirect_and_provider_retry_cannot_disclose_after_revoke(store, monkeypatch, status):
    project(store, "P", "S")
    consent(store)
    seen = []

    async def respond(self, request):
        seen.append(request.url.host)
        consent(store, revoke=True)
        return httpx2.Response(
            status, headers={"location": "https://other.test/v1/chat/completions"}
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    client = ModelClient(Router.for_project(models(), store, "P"), store)
    with pytest.raises(PolicyViolation if status == 503 else ModelUnavailableError):
        await run(client)
    assert seen == ["first.test"]
    if status == 503:
        assert store.read("S", types=["error"])[-1].payload["policy_violation"]


@pytest.mark.parametrize("version", [1, 2])
def test_historical_calls_never_gain_a_consent_reference(version):
    payload = ev.payload_class("model_call_started", version).model_validate(
        dict(
            call_id="prior",
            provider="openai",
            model="m",
            role=ModelRole.WORKER,
            classification=LEVEL,
        )
    )
    event = ev.Event.build(payload, session_id="S", seq=0, actor=Actor.AGENT)
    parsed = event.parsed()
    assert isinstance(parsed, ev.ModelCallStarted) and parsed.disclosure_consent_id is None


@pytest.mark.anyio
async def test_grant_cannot_override_provider_ceiling_or_change_of_host(store):
    from dataclasses import replace

    project(store, "P", "S")
    consent(store)
    cfg = models()
    original = cfg.providers["first"]
    for changed in (
        replace(original, allowed_classifications=(Classification.PUBLIC,)),
        replace(original, base_url="https://replacement.test/v1"),
    ):
        cfg.providers["first"] = changed
        client = ModelClient(Router.for_project(cfg, store, "P"), store)
        with pytest.raises(PolicyViolation):
            await run(client)
    assert not store.read("S", types=["model_call_started"])


@pytest.mark.anyio
async def test_openai_adapter_posts_only_to_the_reviewed_environment_endpoint(store, monkeypatch):
    project(store, "P", "S")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://approved.test/v1")
    cfg = ModelsConfig.from_dict(
        {
            "providers": {
                "openai": {
                    "allowed_classifications": ["confidential"],
                    "api": "chat",
                    "api_key": "none",
                }
            },
            "roles": {"worker": "openai:m"},
        }
    )
    grant = store.append(
        ev.ModelDisclosureConsented(
            project_id="P", provider="openai", endpoint_host="approved.test", classification=LEVEL
        ),
        session_id=None,
        actor=Actor.USER,
    )
    monkeypatch.setenv("OPENAI_BASE_URL", "https://replacement.test/v1")
    destinations = []

    async def receive(_transport, request):
        destinations.append(str(request.url))
        return httpx2.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", receive)
    client = ModelClient(Router.for_project(cfg, store, "P"), store)
    result = await run(client)
    assert result.route.disclosure_consent_id == grant.id
    assert destinations == ["https://approved.test/v1/chat/completions"]


@pytest.mark.anyio
async def test_policy_blocked_sdk_retry_can_fall_back_to_an_authorized_provider(store, monkeypatch):
    project(store, "P", "S")
    consent(store)
    remaining = consent(store, "second")
    seen = []

    async def respond(_transport, request):
        seen.append(request.url.host)
        if request.url.host == "first.test":
            consent(store, revoke=True)
            return httpx2.Response(503, headers={"retry-after-ms": "1"})
        return httpx2.Response(
            200,
            json={
                "id": "result",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "complete"},
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    client = ModelClient(Router.for_project(models(), store, "P"), store)
    result = await run(client)
    assert seen == ["first.test", "second.test"]
    assert result.route.disclosure_consent_id == remaining.id
    failed = store.read("S", types=["model_call_failed"])
    assert len(failed) == 1 and "authorization changed" in failed[0].payload["error"]
    assert store.read("S", types=["model_route_fallback"])[0].payload["next_model"] == "second:m"
