"""Researcher-facing source discovery and reads scoped to this project and destination."""

from __future__ import annotations

import json
import re
import tomllib
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

import httpx2
from pydantic import ValidationError

from bioquorum.application import workspace
from bioquorum.connectors.institution import (
    AccessDeniedError,
    Query,
    ReadResult,
    Selection,
    SourceConfig,
    fixture_reader,
    gateway_reader,
)
from bioquorum.core.enums import Actor, PermissionClass, PermissionScope
from bioquorum.core.institution import SourceMetadata, SourceSnapshot
from bioquorum.policy.classification import allows
from bioquorum.policy.permissions import PermissionRequest
from bioquorum.policy.secrets import SecretError, require_recordable, resolve_secret
from bioquorum.tools import ToolContext, invoke
from bioquorum.tools.institution import institutional_registry

if TYPE_CHECKING:
    from bioquorum.application.controls import ResearchControls

_FIXTURE = Path(__file__).with_name("examples") / "institutional-sources.json"


class SourceConfigurationError(ValueError):
    """A project selection or its user-owned gateway mapping is invalid."""


def _configs(ws: workspace.Workspace) -> dict[str, SourceConfig]:
    local = ws.config.get("institutional_sources", {})
    if not isinstance(local, dict):
        raise SourceConfigurationError("Invalid institutional source configuration")
    try:
        output = {}
        trusted: dict | None = None
        for alias, settings in local.items():
            if not isinstance(settings, dict) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", alias):
                raise ValueError
            require_recordable(alias)
            if settings.get("mode") == "gateway":
                # A project can select an alias, never an endpoint or bearer destination.
                if settings != {"mode": "gateway"}:
                    raise ValueError
                if trusted is None:
                    path = ws.user_config_path or workspace.global_config_path()
                    if path.absolute().is_relative_to(ws.root) or path.resolve().is_relative_to(
                        ws.root
                    ):
                        raise ValueError
                    trusted = (
                        tomllib.loads(path.read_text()).get("institutional_gateways", {})
                        if path.is_file()
                        else {}
                    )
                if not isinstance(trusted, dict):
                    raise ValueError
                entry = trusted.get(alias)
                if not isinstance(entry, dict) or not isinstance(entry.get("local_projects"), list):
                    raise ValueError
                if ws.project_id not in entry["local_projects"]:
                    continue
                settings = {k: v for k, v in entry.items() if k != "local_projects"}
                settings["mode"] = "gateway"
            elif settings.get("mode") != "fixture":
                raise ValueError
            config = SourceConfig.model_validate(
                {"clearance": settings.get("classification"), **settings}
            )
            output[alias] = config
    except (ValueError, TypeError, OSError, AttributeError):
        raise SourceConfigurationError(
            "Invalid institutional source configuration or user-owned gateway mapping"
        ) from None
    return output


def permitted_sources(ws: workspace.Workspace) -> list[dict]:
    if not ws.institutional_sources_configured:
        return []
    return [
        {
            "source_id": alias,
            "source_kind": config.kind,
            "source_instance": config.instance,
            "classification": config.classification.value,
            "mode": config.mode,
        }
        for alias, config in _configs(ws).items()
        if allows(config.classification, ws.classification)
        and allows(ws.classification, config.clearance)
    ]


def _current_workspace(controls: ResearchControls) -> workspace.Workspace:
    from bioquorum.application.settings import project_state

    project_state(controls)
    return controls.ws


def sources(controls: ResearchControls) -> list[dict]:
    if controls.demo or not controls.ws.institutional_sources_configured:
        return []
    return permitted_sources(_current_workspace(controls))


@asynccontextmanager
async def _reader(config: SourceConfig, proxy: str | None):
    if config.mode == "fixture":
        yield fixture_reader(json.loads(_FIXTURE.read_text())[config.kind])
    else:
        async with httpx2.AsyncClient(
            proxy=proxy,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx2.Timeout(12.0),
            headers={"Accept-Encoding": "identity"},
        ) as client:
            yield gateway_reader(config, client)


def _policy(ws: workspace.Workspace, alias: str):
    policy = workspace.default_permissions(ws, allow=[], servers=[])
    policy.grant(
        PermissionClass.CONNECTOR,
        f"institution:{alias}",
        PermissionScope.PROJECT,
        project_id=ws.project_id,
    )
    return policy


def _permitted(ws: workspace.Workspace, alias: str, config: SourceConfig) -> bool:
    request = PermissionRequest(
        PermissionClass.CONNECTOR, f"institution:{alias}", project_id=ws.project_id
    )
    return (
        _policy(ws, alias).lookup(request) is not None
        and allows(config.classification, ws.classification)
        and allows(ws.classification, config.clearance)
    )


def require_retention(controls: ResearchControls, source: SourceMetadata) -> None:
    """Recheck the specific destination and record at the local write boundary."""
    current = _current_workspace(controls)
    config = _configs(current).get(source.source_id)
    if (
        config is None
        or source.source_instance != config.instance
        or source.source_kind != config.kind
        or source.source_project_id not in config.projects
        or not allows(source.classification, config.classification)
        or not _permitted(current, source.source_id, config)
    ):
        raise ValueError("Access denied: refresh the institution selection and its clearance")


async def _read(
    controls: ResearchControls, alias: str, query: Query, expected_source_instance: str | None
) -> tuple[ReadResult, list[SourceSnapshot]]:
    if controls.demo or not controls.ws.institutional_sources_configured:
        raise LookupError("Institutional source is unavailable for this project")
    ws = _current_workspace(controls)
    config = _configs(ws).get(alias)
    if config is None:
        raise LookupError("Institutional source is unavailable for this project")
    if expected_source_instance is not None and expected_source_instance != config.instance:
        raise ValueError("The configured source instance changed. Select the source again.")
    if query.source_project_id not in config.projects:
        raise ValueError("Query is outside the configured source project scope")
    request = PermissionRequest(
        PermissionClass.CONNECTOR, f"institution:{alias}", project_id=ws.project_id
    )
    policy = _policy(ws, alias)
    level = ws.classification
    if policy.lookup(request) is not None:
        level = controls.store.authorize_institutional_read(
            ws.project_id, config.classification, config.clearance
        )
        if config.credential:
            # Register the runtime secret before invoke records any researcher-supplied ID.
            # Missing credentials are reported by the audited read.
            with suppress(SecretError):
                resolve_secret(config.credential)
    for value in query.model_dump(exclude_none=True).values():
        require_recordable(value)
    context = ToolContext(
        store=controls.store,
        session_id=None,
        actor=Actor.USER,
        project_id=ws.project_id,
        classification=level,
        permissions=policy,
        workdir=ws.root,
    )
    reports: list[ReadResult] = []
    snapshots: list[SourceSnapshot] = []
    async with _reader(config, ws.outbound_proxy()) as read:

        def check_scope() -> None:
            current = _current_workspace(controls)
            if _configs(current).get(alias) != config or not _permitted(current, alias, config):
                raise AccessDeniedError

        async def checked_page(params: dict[str, str]) -> dict:
            # Revocation while awaiting the last page must also discard its response.
            check_scope()
            page = await read(params)
            check_scope()
            return page

        registry = institutional_registry(alias, config, checked_page, reports, snapshots)
        tool = registry.get(
            "institutional_read" if isinstance(query, Selection) else "institutional_search"
        )
        result = await invoke(tool, query.model_dump(exclude_none=True), context)
    if result.is_error:
        raise ValueError(result.text())
    return reports[0], snapshots


async def search(
    controls: ResearchControls,
    source_id: str,
    source_project_id: str,
    sample_id: str | None = None,
    *,
    expected_source_instance: str | None = None,
) -> dict:
    try:
        query = Query(source_id=source_id, source_project_id=source_project_id, sample_id=sample_id)
    except ValidationError:
        raise ValueError("Invalid source project or sample identifier") from None
    report, _ = await _read(controls, source_id, query, expected_source_instance)
    return report.model_dump(mode="json", exclude={"records": {"__all__": {"filename"}}})


async def read_snapshot(
    controls: ResearchControls,
    source_id: str,
    source_project_id: str,
    sample_id: str,
    record_id: str,
    revision: str | None = None,
    *,
    expected_source_instance: str | None = None,
) -> SourceSnapshot:
    try:
        query = Selection(
            source_id=source_id,
            source_project_id=source_project_id,
            sample_id=sample_id,
            record_id=record_id,
            revision=revision,
        )
    except ValidationError:
        raise ValueError("Invalid source record selection") from None
    _, records = await _read(controls, source_id, query, expected_source_instance)
    return records[0]
