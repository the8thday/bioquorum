"""Pick a model for a role under the project's classification (ARCHITECTURE.md §6.1, ADR-013).

Order is fixed: filter providers by classification first, then walk the role's chain.
A role with nothing allowed raises PolicyViolation; there is no silent downgrade.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, ModelRole
from bioquorum.models.config import ModelsConfig, ModelSpec, ProviderConfig
from bioquorum.policy.classification import PolicyViolation
from bioquorum.storage.events import EventStore


class WorkerDeniedError(ValueError):
    """A configured worker was explicitly selected but is not eligible for this project."""


@dataclass(frozen=True)
class Route:
    role: ModelRole
    spec: ModelSpec
    provider: ProviderConfig
    disclosure_consent_id: str | None = None
    before_send: Callable[[str], None] | None = field(default=None, compare=False, repr=False)

    @property
    def family(self) -> str:
        return self.provider.family


@dataclass(frozen=True)
class Router:
    config: ModelsConfig
    worker: ModelSpec | None = None
    store: EventStore | None = None
    project_id: str | None = None

    @classmethod
    def for_project(cls, config: ModelsConfig, store: EventStore, project_id: str) -> Router:
        """Bind model selection to the current grant projection for one project."""
        return cls(config, store=store, project_id=project_id)

    def worker_options(self, classification: Classification) -> dict[str, bool]:
        names = dict.fromkeys(
            [str(s) for chain in self.config.roles.values() for s in chain]
            + list(self.config.declared_models)
        )
        return {
            name: self.allowed(spec, classification)
            for name in names
            if (spec := ModelSpec.parse(name)).provider in self.config.providers
        }

    def select_worker(
        self, name: str, classification: Classification, *, session_id: str | None = None
    ) -> Router:
        options = self.worker_options(classification)
        if name not in options:
            raise ValueError("Worker model is not configured")
        spec = ModelSpec.parse(name)
        if not options[name]:
            provider = self.config.providers[spec.provider]
            if (
                classification in provider.allowed_classifications
                and provider.requires_disclosure(classification)
                and session_id is not None
                and self.store is not None
            ):
                message = f"Disclosure consent required for worker provider '{provider.name}'"
                self.store.append(
                    ev.ErrorOccurred(
                        where="models.route:worker", error=message, policy_violation=True
                    ),
                    actor=Actor.SYSTEM,
                    session_id=session_id,
                )
            raise WorkerDeniedError(
                f"Worker model is not permitted for {classification.value} data"
            )
        return replace(self, worker=spec)

    def allowed(self, spec: ModelSpec, classification: Classification) -> bool:
        return self.route(ModelRole.WORKER, spec, classification) is not None

    def route(
        self, role: ModelRole, spec: ModelSpec, classification: Classification
    ) -> Route | None:
        provider = self.config.providers[spec.provider]
        allowed, grant = self.provider_access(provider, classification)
        return Route(role, spec, provider, grant) if allowed else None

    def provider_access(
        self, provider: ProviderConfig, classification: Classification
    ) -> tuple[bool, str | None]:
        if classification not in provider.allowed_classifications:
            return False, None
        if not provider.requires_disclosure(classification):
            return True, None
        if self.store is None or self.project_id is None:
            return False, None
        grant = self.store.model_disclosure_grant(
            self.project_id, provider.name, provider.endpoint_host, classification
        )
        return grant is not None, grant

    def chain(self, role: ModelRole, classification: Classification) -> list[Route]:
        """All usable routes for ``role`` in preference order (fallbacks included)."""
        cfg = self.config
        if role is ModelRole.WORKER and self.worker is not None:
            specs = [self.worker]
        elif role is ModelRole.REVIEWER and cfg.reviewer_auto:
            candidates = sorted(cfg.review_scores, key=lambda s: -cfg.review_scores[s])
            specs = [
                ModelSpec.parse(s)
                for s in candidates
                if ModelSpec.parse(s).provider in cfg.providers
            ]
            if cfg.prefer_different_family:
                worker = self.chain(ModelRole.WORKER, classification)
                wf = worker[0].family if worker else None
                specs.sort(key=lambda s: cfg.providers[s.provider].family == wf)  # stable
        else:
            specs = cfg.roles.get(role) or []
        if not specs and role is not ModelRole.WORKER:
            # planner / summarizer / reviewer fall back to the worker (ADR-013)
            return [
                replace(r, role=role)
                for r in replace(self, worker=None).chain(ModelRole.WORKER, classification)
            ]
        return [route for s in specs if (route := self.route(role, s, classification)) is not None]

    def require_chain(self, role: ModelRole, classification: Classification) -> list[Route]:
        routes = self.chain(role, classification)
        if not routes:
            configured = (
                self.config.roles.get(role) or self.config.roles.get(ModelRole.WORKER) or []
            )
            raise PolicyViolation(
                f"no model for role '{role}' is allowed for '{classification}' data "
                f"(configured: {', '.join(map(str, configured)) or 'none'})"
            )
        return routes

    def resolve(self, role: ModelRole, classification: Classification) -> Route:
        return self.require_chain(role, classification)[0]
