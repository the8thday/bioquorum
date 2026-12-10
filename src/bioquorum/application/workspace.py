"""Composition root: turn a project directory into a ready ToolContext and registry.

Layout of a project::

    <root>/bioquorum.toml          # optional; [mcp.servers.<name>] etc.
    <root>/.bioquorum/project.json # project id, name, classification
    <root>/.bioquorum/bioquorum.db # event store
    <root>/.bioquorum/cas/         # content-addressed store

CLI and workbench share this composition so lower layers stay injectable.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tomllib
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from bioquorum.application.environment import (
    IncompleteEnvironmentError,
    project_environment,
    selected_lock_kind,
    uses_pixi,
)
from bioquorum.application.research_options import AgentOptions, WorkspaceError, parse_options
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification, PermissionClass, PermissionScope
from bioquorum.core.ids import new_id
from bioquorum.core.verification import EnvironmentLockKind
from bioquorum.mcp.client import McpConnection, ServerConfig, StdioLaunch
from bioquorum.models.config import ModelsConfig
from bioquorum.policy.egress import loopback_proxy_url
from bioquorum.policy.permissions import Asker, PermissionPolicy
from bioquorum.policy.secrets import redact
from bioquorum.provenance.cas import ContentStore
from bioquorum.runtime.manager import KernelFactory, KernelManager, jupyter_factory
from bioquorum.runtime.sandbox import (
    Isolation,
    SandboxSpec,
    bwrap_argv,
    bwrap_available,
    choose_isolation,
    seatbelt_argv,
    seatbelt_available,
)
from bioquorum.storage.db import Database
from bioquorum.storage.events import EventStore
from bioquorum.tools.builtin.packages import environment_lock
from bioquorum.tools.context import ToolContext

STATE_DIR = ".bioquorum"
CONFIG_FILE = "bioquorum.toml"


def global_config_path() -> Path:
    """``$BQ_CONFIG`` if set (tests point it elsewhere), else ``~/.bioquorum/config.toml``."""
    env = os.environ.get("BQ_CONFIG")
    return Path(env) if env else Path.home() / ".bioquorum" / "config.toml"


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def settings_overlay(config: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Changing a role must leave its formerly selected model available in the picker."""
    merged = _merge(config, patch)
    if "roles" in patch or "models" in patch:
        models = dict(merged.get("models", {}))
        if "roles" in patch:
            for chain in ModelsConfig.from_dict(config).roles.values():
                for spec in chain:
                    models.setdefault(str(spec), {})
        for spec in patch.get("models", {}):
            models[spec] = {k: v for k, v in models[spec].items() if v is not None}
        merged["models"] = models
    return merged


class ProjectBusyError(WorkspaceError):
    pass


# The v0.8 confirmation reproduced the current profile on the six frozen cases (ADR-038).
RECOMMENDED: dict[str, Any] | None = {"binding": True}
MINIMAL = {
    "binding": False,
    "binding_retries": 0,
    "compact_at_bytes": None,
    "skills": False,
    "program_context": False,
    "project_notes": False,
    "literature_subtasks": False,
    "source_to_kernel": False,
    "references": False,
    "vision": False,
    "coverage": False,
    "first_pass": False,
    "evidence_skills": False,
    "plan_default": False,
}


def profile_settings(name: str) -> dict[str, Any]:
    if name == "minimal":
        return MINIMAL.copy()
    if name == "recommended" and RECOMMENDED is not None:
        return {**MINIMAL, **RECOMMENDED}
    if name == "custom":
        return {}
    raise WorkspaceError("Unknown or unevaluated research profile")


@dataclass
class Workspace:
    root: Path
    project_id: str
    name: str
    classification: Classification
    data_dirs: list[Path] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)
    base_config: dict[str, Any] | None = None
    user_config_path: Path | None = None

    @property
    def institutional_sources_configured(self) -> bool:
        """An explicit project selection, including a malformed one that needs a diagnostic."""
        return self.config.get("institutional_sources", {}) != {}

    def public_sources_enabled(self, *, standard_registry: bool = True) -> bool:
        # Injected registries pin the tool set for offline examples and controlled runs.
        default = standard_registry and self.classification == Classification.PUBLIC
        return self.config.get("connectors", {}).get("public_sources", default) is True

    @property
    def state_dir(self) -> Path:
        return self.root / STATE_DIR

    def database(self) -> Database:
        return Database.at(self.state_dir / "bioquorum.db")

    def cas(self) -> ContentStore:
        return ContentStore(self.state_dir / "cas")

    def project_specialists(self):
        from bioquorum.skills.specialists import load_specialists

        profiles = load_specialists(self.state_dir / "agents")
        return {
            name: spec
            for name, spec in profiles.items()
            if redact(spec.model_dump_json()) == spec.model_dump_json()
        }

    def project_skills(self, *, include_disabled: bool = False):
        from bioquorum.skills.loader import (
            DOMAIN_SKILLS,
            EVIDENCE_SKILLS,
            builtin_catalog,
            discover,
        )

        opts = self.agent_options()
        names = (EVIDENCE_SKILLS if opts.evidence_skills else set()) | (
            DOMAIN_SKILLS if opts.domain_skills else set()
        )
        catalog = {k: v for k, v in builtin_catalog().items() if k in names} if names else {}
        catalog.update(discover(self.state_dir / "skills"))
        for name, entry in self.config.get("extensions", {}).get("skills", {}).items():
            if not entry:
                continue
            if entry.get("version"):
                package = discover(self.state_dir / "installed-skills" / entry["version"])
                if name in package:
                    catalog[name] = package[name]
            if not include_disabled and not entry.get("enabled", True):
                catalog.pop(name, None)
        return catalog

    def mcp_servers(self, *, include_disabled: bool = False) -> list[ServerConfig]:
        servers = dict(self.config.get("mcp", {}).get("servers", {}))
        for name, entry in self.config.get("extensions", {}).get("connectors", {}).items():
            if not entry:
                continue
            if entry.get("config"):
                servers[name] = entry["config"]
            if not include_disabled and not entry.get("enabled", True):
                servers.pop(name, None)
        out = []
        for name, data in servers.items():
            data = dict(data)
            if data.get("replay"):  # cassette paths are relative to the project root
                data["replay"] = str((self.root / data["replay"]).resolve())
            out.append(ServerConfig.from_dict(name, data))
        return out

    def outbound_proxy(self) -> str | None:
        value = self.config.get("security", {}).get("outbound_proxy")
        try:
            return None if value is None else loopback_proxy_url(value)
        except ValueError as exc:
            raise WorkspaceError(f"[security] {exc}") from None

    def mcp_connection(self, cfg: ServerConfig) -> McpConnection:
        @contextmanager
        def sandboxed_command():
            assert cfg.command is not None
            executable = (
                str((self.root / cfg.command).absolute())
                if os.sep in cfg.command
                else shutil.which(cfg.command)
            )
            if executable is None or not os.access(executable, os.X_OK):
                raise WorkspaceError("The selected isolated MCP executable is unavailable")
            if Path(executable).absolute() != Path(sys.executable).absolute():
                executable = str(Path(executable).resolve(strict=True))
            roots = tuple((self.root / path).resolve(strict=True) for path in cfg.read_paths)
            with TemporaryDirectory(prefix="bq-mcp-") as workdir:
                spec = SandboxSpec(workdir=workdir, read_only=roots, macos=True, standalone=True)
                mode = choose_isolation(
                    spec,
                    available=bwrap_available(),
                    macos_supported=seatbelt_available(),
                    required=True,
                )
                prefix = (
                    seatbelt_argv(spec, executable=executable, writable=(workdir,))
                    if mode is Isolation.SEATBELT
                    else bwrap_argv(spec, executable=executable)
                )
                yield StdioLaunch(
                    tuple([*prefix, executable, *cfg.args]),
                    workdir,
                    {"PATH": "/usr/bin:/bin", "HOME": workdir, "TMPDIR": workdir},
                )

        return McpConnection(
            cfg,
            outbound_proxy=self.outbound_proxy(),
            isolated_stdio=sandboxed_command if cfg.isolated else None,
        )

    def models_config(self) -> ModelsConfig:
        return ModelsConfig.from_dict(self.config)

    @property
    def profile_name(self) -> str:
        return self.config.get("profile", {}).get("name", "custom")

    def agent_options(self) -> AgentOptions:
        preset = profile_settings(self.profile_name)
        configured = self.config.get("agent", {})
        cfg = (
            {**configured, **preset} if self.profile_name == "minimal" else {**preset, **configured}
        )
        return parse_options(cfg, self.profile_name)

    def readable_roots(self) -> list[Path]:
        return [self.root, *self.data_dirs]

    # ---------------------------------------------------------- kernel isolation (ADR-017)

    @property
    def isolation_required(self) -> bool:
        """Only public projects may ever run code outside the sandbox."""
        return self.classification is not Classification.PUBLIC

    def kernel_network(self) -> bool:
        """``[kernel] network = true``: the user's explicit choice, public projects only."""
        wanted = self.config.get("kernel", {}).get("network", False)
        if type(wanted) is not bool:
            raise WorkspaceError("[kernel] network must be true or false")
        if wanted and self.isolation_required:
            raise WorkspaceError(
                f"[kernel] network = true is only allowed in public projects; this project is "
                f"{self.classification.value}. Kernel code reaches the network through tools."
            )
        if wanted and self.outbound_proxy() is not None:
            raise WorkspaceError(
                "Kernel network is unavailable when an outbound proxy is configured"
            )
        return wanted

    def kernel_sandbox(self) -> SandboxSpec:
        """Project dir read-write; data dirs read-only. The kernel must not touch BioQuorum's
        own state (event log, CAS) or the files that decide what runs outside the sandbox
        next time (MCP server commands in the config, git hooks)."""
        protected = [
            self.root / name
            for name in (CONFIG_FILE, ".git", ".bq-env", ".pixi", "pixi.toml", "pixi.lock")
        ]
        macos = self.config.get("kernel", {}).get("macos_sandbox", False)
        if type(macos) is not bool:
            raise WorkspaceError("[kernel] macos_sandbox must be true or false")
        return SandboxSpec(
            workdir=self.root,
            read_only=(*self.data_dirs, *protected),
            hidden=(self.state_dir,),
            network=self.kernel_network(),
            macos=macos,
        )

    def requires_sandbox(self, spec: SandboxSpec) -> bool:
        return self.isolation_required or spec.macos or self.outbound_proxy() is not None

    def kernel_isolation(self) -> Isolation:
        """What kernels of this project will get here. Raises ``IsolationUnavailable`` when the
        project requires isolation and this machine cannot provide it."""
        spec = self.kernel_sandbox()
        return choose_isolation(
            spec,
            available=bwrap_available(),
            macos_supported=spec.macos and seatbelt_available(),
            required=self.requires_sandbox(spec),
        )


@contextmanager
def project_lock(root: Path):
    """Own project operations and crash recovery across CLI and workbench processes."""
    with (root / STATE_DIR / "workbench.lock").open("a+b") as handle:
        if not handle.tell():
            handle.write(b"\0")
            handle.flush()
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ProjectBusyError(
                "Another research command or workbench owns this project"
            ) from None
        yield


def find_root(start: Path) -> Path | None:
    if not start.exists():
        return None
    resolved = start.resolve()
    for d in (resolved, *resolved.parents):
        if (d / STATE_DIR / "project.json").is_file():
            return d
    return None


def init_project(
    root: Path,
    *,
    name: str | None = None,
    classification: Classification = Classification.INTERNAL,
    use_recommended: bool = True,
) -> Workspace:
    root = root.resolve()
    meta = root / STATE_DIR / "project.json"
    if meta.exists():
        raise WorkspaceError(f"already a BioQuorum project: {root}")
    ws = Workspace(
        root=root, project_id=new_id(), name=name or root.name, classification=classification
    )
    ws.state_dir.mkdir(parents=True, exist_ok=True)
    recommended = (
        profile_settings("recommended") if use_recommended and RECOMMENDED is not None else None
    )
    created = ev.ProjectCreated(
        project_id=ws.project_id,
        name=ws.name,
        root_dir=str(root),
        classification=classification,
        recommended_agent=recommended,
    )
    if recommended is not None:
        ws.config = {"profile": {"name": "recommended"}, "agent": recommended}
    EventStore(ws.database()).append(created, session_id=None, actor=Actor.USER)
    meta.write_text(
        json.dumps(
            {"project_id": ws.project_id, "name": ws.name, "classification": classification.value},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return ws


def load(start: Path, *, global_config: Path | None = None) -> Workspace:
    root = find_root(start)
    if root is None:
        raise WorkspaceError(f"no BioQuorum project at or above {start}; run `bq project init`")
    meta = json.loads((root / STATE_DIR / "project.json").read_text(encoding="utf-8"))
    classification = Classification(meta["classification"])
    config: dict[str, Any] = {}
    global_config = global_config or global_config_path()
    if global_config.is_file():
        config = tomllib.loads(global_config.read_text(encoding="utf-8"))
        # Gateway mappings remain in the user file. Only a project's own selector opts it in.
        config.pop("institutional_gateways", None)
        config.pop("institutional_sources", None)
    cfg = root / CONFIG_FILE
    if cfg.is_file():  # project settings override global ones
        config = _merge(config, tomllib.loads(cfg.read_text(encoding="utf-8")))
    store = EventStore(Database.at(root / STATE_DIR / "bioquorum.db"))
    try:
        for event in store.read(None, types=[ev.ProjectCreated.event_type]):
            if event.payload["project_id"] != meta["project_id"]:
                continue
            classification = Classification(event.payload["classification"])
            recommended = event.payload.get("recommended_agent")
            if recommended is not None:
                switches = config.get("agent", {})
                customized = any(
                    switches[k] != recommended[k] for k in switches.keys() & recommended.keys()
                )
                default_name = "custom" if customized else "recommended"
                config = _merge({"profile": {"name": default_name}, "agent": recommended}, config)
            break
        base_config = copy.deepcopy(config)
        for event in store.read(None, types=[ev.ProjectSettingsChanged.event_type]):
            if event.payload["project_id"] == meta["project_id"]:
                patch = event.payload["patch"]
                classification = Classification(
                    patch.get("project", {}).get("classification", classification)
                )
                config = settings_overlay(config, patch)
    finally:
        store.db.engine.dispose()
    project = config.get("project", {})
    data_dirs = [(root / d).resolve() for d in project.get("data_dirs", [])]
    return Workspace(
        root=root,
        project_id=meta["project_id"],
        name=project.get("display_name", meta["name"]),
        classification=classification,
        data_dirs=data_dirs,
        config=config,
        base_config=base_config,
        user_config_path=global_config.absolute(),
    )


def start_session(ws: Workspace, store: EventStore, title: str) -> str:
    session_id = new_id()
    store.append(
        ev.SessionCreated(project_id=ws.project_id, title=redact(title)),
        session_id=session_id,
        actor=Actor.USER,
    )
    return session_id


def default_permissions(
    ws: Workspace,
    *,
    allow: list[PermissionClass],
    servers: list[ServerConfig],
    ask: Asker | None = None,
) -> PermissionPolicy:
    """What starting a BioQuorum server implies the user has agreed to.

    Reading inside the project and its data dirs, and running Python, are granted for the
    project. Configured MCP servers count as consented to. Everything else (network,
    connectors) needs an explicit ``--allow``. The MCP host usually adds its own per-call
    confirmation on top.
    """
    policy = PermissionPolicy(ask)
    scope, pid = PermissionScope.PROJECT, ws.project_id
    for d in ws.readable_roots():
        policy.grant(PermissionClass.READ_FS, str(d), scope, project_id=pid)
    policy.grant(PermissionClass.EXECUTE, "python", scope, project_id=pid)
    if uses_pixi(ws.root, configured=bool(ws.config.get("kernel", {}).get("pixi"))):
        policy.grant(PermissionClass.EXECUTE, "r", scope, project_id=pid)
    for s in servers:
        policy.grant(PermissionClass.EXTERNAL_MCP, f"mcp:{s.name}", scope, project_id=pid)
    for perm in allow:
        policy.grant(perm, "*", PermissionScope.GLOBAL)
    for permission, target in ws.config.get("permissions", {}).get("revoked", []):
        policy.revoke(PermissionClass(permission), target)
    return policy


def tool_context(
    ws: Workspace,
    store: EventStore,
    session_id: str,
    permissions: PermissionPolicy,
    *,
    kernel_factory: KernelFactory | None = None,
    env_lock_hash: str | None = None,
    env_lock_kind: EnvironmentLockKind | None = None,
) -> ToolContext:
    """``env_lock_hash`` describes a caller-supplied ``kernel_factory``; without one, the
    project's own environment and lock are used."""
    lock_hash = env_lock_hash
    custom_factory = kernel_factory is not None

    def environment_factory() -> tuple[KernelFactory, str | None, EnvironmentLockKind | None]:
        try:
            python, lock = project_environment(
                ws.root, use_pixi=bool(ws.config.get("kernel", {}).get("pixi", False))
            )
        except IncompleteEnvironmentError as exc:
            message = str(exc)

            async def unavailable(_language: str):
                raise IncompleteEnvironmentError(message)

            return unavailable, None, None
        spec = ws.kernel_sandbox()
        return (
            jupyter_factory(
                ws.root,
                sandbox=spec,
                require_isolation=ws.requires_sandbox(spec),
                python_executable=python,
                observe_lineage=bool(ws.config.get("kernel", {}).get("lineage", False)),
            ),
            lock,
            selected_lock_kind(ws.root, python, lock),
        )

    if kernel_factory is None:
        # Protect the configuration even when the project did not supply one.
        (ws.root / CONFIG_FILE).touch(exist_ok=True)
        kernel_factory, lock_hash, env_lock_kind = environment_factory()
    manager = KernelManager(kernel_factory)
    ctx = ToolContext(
        store=store,
        session_id=session_id,
        permissions=permissions,
        project_id=ws.project_id,
        classification=ws.classification,
        cas=ws.cas(),
        kernels=manager,
        workdir=ws.root,
        env_lock_hash=lock_hash,
        env_lock_kind=env_lock_kind,
        outbound_proxy=ws.outbound_proxy(),
    )

    if not custom_factory:

        async def _refresh_environment() -> None:
            new_factory, ctx.env_lock_hash, ctx.env_lock_kind = environment_factory()
            await ctx.require_kernels().replace_factory(new_factory)

        @asynccontextmanager
        async def kernel_environment():
            async with environment_lock(ws.root).read_lock():
                python, lock = project_environment(
                    ws.root, use_pixi=bool(ws.config.get("kernel", {}).get("pixi"))
                )
                kind = selected_lock_kind(ws.root, python, lock)
                if (lock, kind) != (
                    ctx.env_lock_hash,
                    ctx.env_lock_kind,
                ) and ctx.on_environment_changed is not None:
                    await ctx.on_environment_changed()
                yield ctx.env_lock_hash, ctx.env_lock_kind

        ctx.kernel_environment = kernel_environment
        ctx.on_environment_changed = _refresh_environment

    return ctx
