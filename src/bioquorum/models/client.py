"""Call a model for a role and record the call as events (ARCHITECTURE.md §5.3, §6.1).

``ModelClient.complete`` is what the agent and review layers use. It routes under the
project's classification, writes ``model_call_started`` / ``finished`` / ``failed`` and
walks the fallback chain on failure. It does not write ``assistant_message``: deciding
what the conversation contains is the caller's job.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from copy import copy
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, cast

import httpx2
from pydantic_ai import messages as pa
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.settings import ModelSettings, ThinkingEffort

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, ModelRole
from bioquorum.core.ids import new_id
from bioquorum.core.messages import Message
from bioquorum.models import chatgpt_plan
from bioquorum.models.cassette import CassetteMode, ModelCassette, request_key
from bioquorum.models.convert import ImageLoader, from_provider, to_provider, tool_definitions
from bioquorum.models.registry import ModelFactory, build_model
from bioquorum.models.routing import Route, Router
from bioquorum.policy.classification import PolicyViolation
from bioquorum.policy.secrets import redact
from bioquorum.storage.events import EventStore

_ACTOR = {ModelRole.REVIEWER: Actor.REVIEWER}


class ModelUnavailableError(RuntimeError):
    """Every route in the role's chain failed."""


@dataclass
class Completion:
    message: Message
    route: Route
    model_call_id: str
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: int = 0
    cost_usd: float | None = None


OnDelta = Callable[[str], None]


def _usage(u: Any) -> dict[str, int]:
    return {
        "input_tokens": int(getattr(u, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(u, "output_tokens", 0) or 0),
        "cache_read_tokens": int(getattr(u, "cache_read_tokens", 0) or 0),
        "cache_write_tokens": int(getattr(u, "cache_write_tokens", 0) or 0),
    }


class ModelClient:
    def __init__(
        self,
        router: Router,
        store: EventStore,
        *,
        cassette: ModelCassette | None = None,
        factory: ModelFactory = build_model,
        prices: dict[str, tuple[float, float]] | None = None,
        image_loader: ImageLoader | None = None,
        outbound_proxy: str | None = None,
        max_output_tokens: int | None = None,
    ) -> None:
        self.router = router
        self.store = store
        self.cassette = cassette
        self.factory = factory
        self.prices = router.config.prices if prices is None else prices
        self.image_loader = image_loader
        self.outbound_proxy = outbound_proxy
        self.max_output_tokens = max_output_tokens
        self.max_retries: int | None = None
        self.reasoning_effort: str | None = None

    def with_reasoning(self, effort: str | None) -> ModelClient:
        """Send ``effort`` on worker calls to models that accept one (ADR-051)."""
        client = copy(self)
        client.reasoning_effort = effort
        return client

    def effort_for(self, role: ModelRole, route: Route) -> str | None:
        if role is not ModelRole.WORKER or self.reasoning_effort is None:
            return None
        if not self.router.config.supports_reasoning_effort(str(route.spec)):
            return None
        return self.reasoning_effort

    def with_worker(
        self, name: str, classification: Classification, *, session_id: str | None = None
    ) -> ModelClient:
        client = copy(self)
        client.router = self.router.select_worker(name, classification, session_id=session_id)
        return client

    def for_evaluation(self, name: str, classification: Classification) -> ModelClient:
        """Pin all role checks to the same eligible candidate, with no fallback."""
        selected = (
            self.router.select_worker(name, classification)
            .resolve(ModelRole.WORKER, classification)
            .spec
        )
        client = copy(self)
        config = replace(
            self.router.config, roles={role: [selected] for role in ModelRole}, reviewer_auto=False
        )
        client.router = replace(self.router, config=config, worker=None)
        return client

    def single_request(
        self, name: str, classification: Classification, *, output_tokens: int
    ) -> ModelClient:
        """Pin one model and disable provider retries for a cost-bounded logical request."""
        client = self.for_evaluation(name, classification)
        client.max_output_tokens = output_tokens
        client.max_retries = 0
        return client

    def _images_for(self, route: Route) -> ImageLoader | None:
        return self.image_loader if str(route.spec) in self.router.config.vision_models else None

    def _cost(self, spec: str, usage: dict[str, int]) -> float | None:
        if spec not in self.prices:
            return None
        p_in, p_out = self.prices[spec]
        if (p_in or p_out) and not (usage["input_tokens"] or usage["output_tokens"]):
            return None
        return (usage["input_tokens"] * p_in + usage["output_tokens"] * p_out) / 1_000_000

    async def _call(
        self,
        route: Route,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        on_delta: OnDelta | None = None,
        effort: str | None = None,
    ) -> tuple[Message, dict[str, int]]:
        spec = str(route.spec)
        image_loader = self._images_for(route)
        variant = spec + "#vision" if image_loader is not None else spec
        if self.max_output_tokens is not None:
            variant += f"#max_output_tokens={self.max_output_tokens}"
        if effort is not None:
            variant += f"#thinking={effort}"
        key = request_key(variant, messages, tools)
        if self.cassette is not None and self.cassette.mode is CassetteMode.REPLAY:
            message, usage = self.cassette.lookup(key)
            if on_delta is not None and message.text():
                on_delta(message.text())
            return message, usage
        params = ModelRequestParameters(
            function_tools=tool_definitions(tools), allow_text_output=True
        )
        history = to_provider(messages, family=route.family, image_loader=image_loader)
        settings: ModelSettings = {}
        if self.max_retries is not None:
            settings["max_retries"] = self.max_retries
        if self.max_output_tokens is not None:
            settings["max_tokens"] = self.max_output_tokens
        if effort is not None:
            settings["thinking"] = cast(ThinkingEffort, effort)
        async with AsyncExitStack() as stack:
            if self.factory is not build_model:
                model = self.factory(route)
            else:

                async def check_request(request: httpx2.Request) -> None:
                    # The ChatGPT SDK refreshes its own account token with the issuer.
                    if route.provider.kind == "chatgpt" and chatgpt_plan.account_request(request):
                        return
                    if route.before_send is not None:
                        route.before_send(request.url.raw_host.decode("ascii").lower())

                if route.provider.kind == "chatgpt":
                    provider, http = await stack.enter_async_context(
                        chatgpt_plan.transport(self.outbound_proxy)
                    )
                    http.event_hooks["request"].append(check_request)
                    model = OpenAIResponsesModel(route.spec.model, provider=provider)
                else:
                    proxy = None if route.provider.is_local else self.outbound_proxy
                    http = await stack.enter_async_context(
                        httpx2.AsyncClient(
                            proxy=proxy,
                            trust_env=proxy is None and not route.provider.is_local,
                            follow_redirects=False,
                            timeout=600,
                            event_hooks={"request": [check_request]},
                        )
                    )
                    model = build_model(route, http_client=http)
            if on_delta is None:
                response = await model.request(history, settings or None, params)
            else:
                async with model.request_stream(history, settings or None, params) as stream:
                    async for event in stream:
                        if isinstance(event, pa.PartStartEvent) and isinstance(
                            event.part, pa.TextPart
                        ):
                            on_delta(event.part.content)
                        elif isinstance(event, pa.PartDeltaEvent) and isinstance(
                            event.delta, pa.TextPartDelta
                        ):
                            on_delta(event.delta.content_delta)
                    response = stream.get()
        message, usage = from_provider(response, family=route.family), _usage(response.usage)
        if self.cassette is not None and self.cassette.mode is CassetteMode.RECORD:
            self.cassette.store(key, spec, message, usage)
        return message, usage

    async def complete(
        self,
        role: ModelRole,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] = (),
        *,
        session_id: str,
        classification: Classification,
        project_id: str | None = None,
        causation_id: str | None = None,
        on_delta: OnDelta | None = None,
    ) -> Completion:
        actor = _ACTOR.get(role, Actor.AGENT)

        def refusal(message: str, cause: str | None = None) -> PolicyViolation:
            self.store.append(
                ev.ErrorOccurred(
                    where=f"models.route:{role}", error=message, policy_violation=True
                ),
                session_id=session_id,
                actor=Actor.SYSTEM,
                causation_id=cause or causation_id,
            )
            return PolicyViolation(message)

        owner = self.store.session_project_id(session_id)
        owners = {p for p in (owner, project_id, self.router.project_id) if p is not None}
        if len(owners) > 1:
            raise refusal("Model request does not belong to the selected project")
        project_id = next(iter(owners), None)
        router = replace(self.router, store=self.store, project_id=project_id)

        def current_level() -> Classification:
            # A pending call keeps the strictest level already seen for this input.
            nonlocal classification
            classification = self.store.effective_classification(
                classification, session_id, project_id
            )
            return classification

        dispatch_denial: PolicyViolation | None = None

        def verify_dispatch(
            route: Route, level: Classification, started_id: str, host: str
        ) -> None:
            # SDKs may retry and wrap hook exceptions as connection errors. Keep the
            # audited decision for the logical attempt, including any further retries.
            nonlocal dispatch_denial
            if dispatch_denial is None:
                if host != route.provider.endpoint_host:
                    dispatch_denial = refusal("Model request destination changed", started_id)
                elif current_level() != level or router.route(role, route.spec, level) != route:
                    dispatch_denial = refusal(
                        "Model disclosure authorization changed before dispatch", started_id
                    )
            if dispatch_denial is not None:
                raise dispatch_denial

        level = current_level()
        try:
            routes = router.require_chain(role, level)
        except PolicyViolation as exc:
            raise refusal(str(exc)) from None
        errors: list[str] = []
        previous_failure: tuple[str, str] | None = None
        for candidate in routes:
            level = current_level()
            route = router.route(role, candidate.spec, level)
            if route is None:
                if not router.chain(role, level):
                    raise refusal(f"No authorized model for role '{role}' and '{level}' data")
                continue
            if previous_failure:
                previous, failed_id = previous_failure
                causation_id = self.store.append(
                    ev.ModelRouteFallback(role=role, previous=previous, next_model=str(route.spec)),
                    session_id=session_id,
                    actor=Actor.SYSTEM,
                    causation_id=failed_id,
                ).id
            call_id = new_id()
            effort = self.effort_for(role, route)
            started = self.store.append(
                ev.ModelCallStarted(
                    call_id=call_id,
                    provider=route.spec.provider,
                    model=route.spec.model,
                    role=role,
                    classification=level,
                    disclosure_consent_id=route.disclosure_consent_id,
                    reasoning_effort=cast(ev.ReasoningEffort | None, effort),
                ),
                session_id=session_id,
                actor=actor,
                causation_id=causation_id,
            )
            t0 = time.monotonic()
            dispatch_denial = None
            try:
                extra: dict[str, Any] = {}
                if on_delta is not None:
                    extra["on_delta"] = on_delta
                if effort is not None:
                    extra["effort"] = effort
                guarded = replace(
                    route, before_send=partial(verify_dispatch, route, level, started.id)
                )
                message, usage = await self._call(guarded, messages, tools, **extra)
            except asyncio.CancelledError:
                self.store.append(
                    ev.ModelCallFailed(
                        call_id=call_id,
                        provider=route.spec.provider,
                        model=route.spec.model,
                        role=role,
                        error="Research stopped",
                    ),
                    session_id=session_id,
                    actor=actor,
                    causation_id=started.id,
                )
                raise
            except Exception as exc:  # try the next route; never leak secrets
                if dispatch_denial is not None:
                    error = str(dispatch_denial)
                elif route.provider.kind == "chatgpt":
                    error = "ChatGPT plan request failed. Check your sign-in, selected model and plan limits in Models & accounts."
                elif self._images_for(route) is not None:
                    error = f"{type(exc).__name__}: Vision-enabled model request failed"
                else:
                    error = redact(f"{type(exc).__name__}: {exc}")[:2000]
                errors.append(f"{route.spec}: {error}")
                failed = self.store.append(
                    ev.ModelCallFailed(
                        call_id=call_id,
                        provider=route.spec.provider,
                        model=route.spec.model,
                        role=role,
                        error=error,
                    ),
                    session_id=session_id,
                    actor=actor,
                    causation_id=started.id,
                )
                if route.provider.kind == "chatgpt":
                    break
                previous_failure = str(route.spec), failed.id
                continue
            latency = int((time.monotonic() - t0) * 1000)
            cost = None if route.provider.kind == "chatgpt" else self._cost(str(route.spec), usage)
            self.store.append(
                ev.ModelCallFinished(
                    call_id=call_id,
                    provider=route.spec.provider,
                    model=route.spec.model,
                    role=role,
                    classification=level,
                    cost_usd=cost or 0.0,
                    cost_known=cost is not None,
                    latency_ms=latency,
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                    cache_read_tokens=usage["cache_read_tokens"],
                    cache_write_tokens=usage["cache_write_tokens"],
                ),
                session_id=session_id,
                actor=actor,
                causation_id=started.id,
            )
            return Completion(message, route, call_id, usage, latency, cost)
        if dispatch_denial is not None:
            raise dispatch_denial
        raise ModelUnavailableError("; ".join(errors) or f"no route for {role}")
