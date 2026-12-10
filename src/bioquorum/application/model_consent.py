"""Researcher commands for disclosure to a configured remote model provider (ADR-065)."""

from bioquorum.application.workspace import Workspace, settings_overlay
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification
from bioquorum.models.config import ProviderConfig
from bioquorum.policy.secrets import require_recordable
from bioquorum.storage.events import EventStore


def _provider_settings(ws: Workspace, store: EventStore) -> tuple[dict, str | None]:
    """Refresh provider settings written by other processes before resolving the destination."""
    config = {"providers": ws.config.get("providers", {})}
    revision = None
    for event in store.read(None, types=[ev.ProjectSettingsChanged.event_type]):
        if event.payload["project_id"] == ws.project_id:
            revision = event.id
            patch = event.payload["patch"]
            if "providers" in patch:
                config = settings_overlay(config, {"providers": patch["providers"]})
    return config["providers"], revision


def disclosure_providers(ws: Workspace, store: EventStore) -> list[str]:
    """Keep retired providers reachable while their grants can still be revoked."""
    providers, _ = _provider_settings(ws, store)
    return list(dict.fromkeys([*providers, *store.active_disclosure_providers(ws.project_id)]))


def reconcile_disclosure_hosts(ws: Workspace, store: EventStore) -> None:
    """At a locked project open, persist observed changes to externally configured hosts."""
    for provider in store.active_disclosure_providers(ws.project_id):
        while True:
            current = disclosure_status(ws, store, provider)
            if (
                not current["configured"]
                or not current["can_revoke"]
                or current["granted_host"] == current["endpoint_host"]
            ):
                break
            try:
                store.append(
                    ev.ModelDisclosureInvalidated(
                        project_id=ws.project_id,
                        provider=provider,
                        grant_id=current["revision"],
                        endpoint_host=current["granted_host"],
                        observed_host=current["endpoint_host"],
                    ),
                    actor=Actor.SYSTEM,
                    session_id=None,
                    causation_id=current["revision"],
                )
            except ev.StaleDisclosureError:
                continue
            break


def disclosure_status(ws: Workspace, store: EventStore, provider: str) -> dict:
    """Describe the actual destination and durable decision behind the human prompt."""
    providers, revision = _provider_settings(ws, store)
    target = (
        ProviderConfig.from_dict(provider, providers[provider]) if provider in providers else None
    )
    state = store.model_disclosure_state(ws.project_id, provider)
    if state is None:
        raise LookupError("Research project not found")
    host = target.endpoint_host if target else state.endpoint_host
    if host is None:
        raise ValueError("Model provider is not configured")
    require_recordable(provider)
    require_recordable(host)
    level = state.project_classification
    grant_id = state.grant_for(host, level) if target else None
    return {
        "provider": provider,
        "endpoint_host": host,
        "classification": level.value,
        "configured": target is not None,
        "local": bool(target and target.is_local),
        "permitted_by_config": bool(target and level in target.allowed_classifications),
        "requires_consent": bool(target and target.requires_disclosure(level)),
        "granted": grant_id is not None,
        "grant_id": grant_id,
        "revision": state.revision,
        "settings_revision": revision,
        "can_revoke": state.granted_level is not None,
        "granted_host": state.endpoint_host if state.granted_level is not None else None,
    }


def set_disclosure(
    ws: Workspace,
    store: EventStore,
    provider: str,
    *,
    grant: bool,
    endpoint_host: str,
    classification: Classification,
    prior_revision: str | None,
) -> dict:
    """Apply the reviewed choice. The projection checks class and revision atomically."""
    before = disclosure_status(ws, store, provider)
    if (
        before["endpoint_host"] != endpoint_host
        or before["classification"] != classification
        or before["revision"] != prior_revision
    ):
        raise ValueError(
            "Model disclosure changed; review the current destination and classification"
        )
    if grant and not (before["permitted_by_config"] and before["requires_consent"]):
        raise ValueError(
            "Model disclosure cannot be granted for this destination and classification"
        )
    if not grant and not before["can_revoke"]:
        raise ValueError("No active model disclosure to revoke")
    payload = ev.ModelDisclosureConsented if grant else ev.ModelDisclosureRevoked
    store.append(
        payload(
            project_id=ws.project_id,
            provider=provider,
            endpoint_host=endpoint_host if grant else before["granted_host"],
            classification=classification,
            prior_revision=prior_revision,
            settings_revision=before["settings_revision"],
        ),
        actor=Actor.USER,
        session_id=None,
    )
    return disclosure_status(ws, store, provider)
