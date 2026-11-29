"""Locate a provisioned, locked Python environment without installing it."""

from __future__ import annotations

import re
from importlib import metadata
from pathlib import Path

from bioquorum.core.hashing import env_lock_hash, sha256_file
from bioquorum.core.verification import EnvironmentLockKind
from bioquorum.runtime.r_environment import r_spec_path
from bioquorum.tools.builtin.packages import (
    PROJECT_ENV_DIR,
    incomplete_install,
    project_env_lock,
    project_env_python,
)


class IncompleteEnvironmentError(ValueError):
    """The project must repair a previously interrupted installation."""


def _pixi_env(root: Path) -> tuple[Path | None, str | None]:
    lock = root / "pixi.lock"
    prefix = root / ".pixi" / "envs" / "default"
    python = next((p for p in (prefix / "bin/python", prefix / "python.exe") if p.is_file()), None)
    if lock.is_file() and python is not None:
        return python, env_lock_hash(lock.read_bytes())
    return None, None


def uses_pixi(root: Path, *, configured: bool) -> bool:
    """Select explicit pixi or a provisioned project manifest, skipping interrupted updates."""
    if configured:
        return True
    if incomplete_install(root, "pixi").exists():
        return False
    return (root / "pixi.toml").is_file() and _pixi_env(root)[0] is not None


def project_environment(root: Path, *, use_pixi: bool) -> tuple[Path | None, str | None]:
    if uses_pixi(root, configured=use_pixi):
        if incomplete_install(root, "pixi").exists():
            raise IncompleteEnvironmentError(
                "The pixi update is incomplete. Retry install_packages to repair it."
            )
        python, lock = _pixi_env(root)
        if python is None or lock is None:
            raise ValueError(
                "The locked pixi environment is missing. Provision it with pixi install --locked."
            )
        return python, lock
    # Auto-detect project-isolated Python environment provisioned via install_packages (ADR-054).
    env_py = project_env_python(root)
    if env_py is not None and not incomplete_install(root, "uv").exists():
        lock = project_env_lock(root)
        if lock:
            return env_py, lock
    return None, None


def selected_lock_kind(
    root: Path, python: Path | None, digest: str | None
) -> EnvironmentLockKind | None:
    """Identify the selected interpreter's lock by path and content, before resolving symlinks."""
    if digest is None:
        return None
    if python and python.is_file():
        prefix = root / ".pixi/envs/default"
        if python in (prefix / "bin/python", prefix / "python.exe"):
            lock = root / "pixi.lock"
            if lock.is_file() and sha256_file(lock) == digest:
                return "pixi"
        if python == project_env_python(root) and project_env_lock(root) == digest:
            return "uv"
    return "unknown"


def package_inventory(root: Path, *, use_pixi: bool) -> dict:
    """Read package metadata without executing code from the project environment."""
    prefix = root / ".pixi/envs/default"
    use_pixi = uses_pixi(root, configured=use_pixi)
    lock = None
    python_available = True
    try:
        _, lock = project_environment(root, use_pixi=use_pixi)
    except ValueError:
        python_available = False
    using_bq_env = not use_pixi and bool(lock)
    packages = []
    if python_available:
        if use_pixi:
            paths = [*prefix.glob("lib/python*/site-packages"), prefix / "Lib/site-packages"]
            dists = metadata.distributions(path=[str(p) for p in paths])
        elif using_bq_env:
            env_dir = root / PROJECT_ENV_DIR
            paths = [*env_dir.glob("lib/python*/site-packages"), env_dir / "Lib/site-packages"]
            dists = metadata.distributions(path=[str(p) for p in paths])
        else:
            dists = metadata.distributions()
        packages = sorted({(d.metadata["Name"], d.version) for d in dists if d.metadata["Name"]})
    r_ready = bool(use_pixi and lock and r_spec_path(prefix))
    r_packages = []
    if r_ready:
        for path in (prefix / "lib/R/library").glob("*/DESCRIPTION"):
            if not path.resolve().is_relative_to(prefix.resolve()):
                continue
            with path.open(encoding="utf-8", errors="replace") as stream:
                description = stream.read(128_000)
            name = re.search(r"^Package:[ \t]*([\w.]+)[ \t]*$", description, re.M)
            version = re.search(r"^Version:[ \t]*([\w.+-]+)[ \t]*$", description, re.M)
            if name and version:
                r_packages.append((name[1], version[1]))
    return {
        "packages": packages,
        "r_packages": sorted(r_packages),
        "r_available": r_ready,
        "lock_hash": lock,
    }
