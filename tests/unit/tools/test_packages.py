"""Tests for ``install_packages`` (ADR-054): validation, deduplication, isolation, and reload."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bioquorum.core.enums import Classification, PermissionClass, PermissionScope
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools.builtin.packages import (
    PROJECT_ENV_DIR,
    PROJECT_LOCK_FILE,
    InstallPackagesArgs,
    make_install_packages_tool,
    normalize_python_name,
    normalize_r_name,
)
from bioquorum.tools.invoke import invoke

pytestmark = pytest.mark.anyio


def _grant_network(ctx) -> None:
    policy = PermissionPolicy()
    policy.grant(PermissionClass.NETWORK, "*", PermissionScope.SESSION, session_id=ctx.session_id)
    ctx.permissions = policy


def _make_fake_dist(site_packages: Path, name: str, version: str = "1.0.0") -> None:
    dist_info = site_packages / f"{name.replace('-', '_')}-{version}.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8"
    )


def _make_fake_r_pkg(root: Path, name: str, version: str = "1.0.0") -> None:
    pkg_dir = root / ".pixi" / "envs" / "default" / "lib" / "R" / "library" / name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "DESCRIPTION").write_text(f"Package: {name}\nVersion: {version}\n", encoding="utf-8")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "--index-url=https://evil.example/simple",
        "-e",
        "scipy @ https://evil.example/scipy.whl",
        "git+https://github.com/org/repo.git",
        "file:///tmp/pkg",
        "../localpkg",
        "/etc/passwd",
        "scipy; rm -rf /",
    ],
)
def test_rejects_unsafe_package_specifiers(bad: str):
    with pytest.raises(ValueError):
        InstallPackagesArgs(packages=[bad])


def test_normalization_helpers():
    assert normalize_python_name("Scikit_Learn>=1.5") == "scikit-learn"
    assert normalize_python_name("BioPython[dev]==1.83") == "biopython"
    assert normalize_r_name("r-Seurat>=5.0") == "seurat"
    assert normalize_r_name("bioconductor-DESeq2") == "deseq2"


async def test_skips_already_installed_python_packages_without_running_installer(ctx, tmp_path: Path):
    env_dir = tmp_path / PROJECT_ENV_DIR
    py = env_dir / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    _make_fake_dist(env_dir / "lib" / "python3.12" / "site-packages", "scipy", "1.14.0")

    calls: list[list[str]] = []

    async def runner(cmd, cwd, env):
        calls.append(list(cmd))
        return 0, "", ""

    _grant_network(ctx)
    ctx.classification = Classification.PUBLIC
    spec = make_install_packages_tool(runner=runner, which=lambda name: f"/usr/bin/{name}")
    res = await invoke(spec, {"packages": ["SciPy>=1.10"]}, ctx)
    assert not res.is_error
    assert calls == []
    data = json.loads(res.text())
    assert data["status"] == "already_installed"
    assert data["already_installed"] == ["SciPy>=1.10"]
    assert data["installed"] == []


async def test_installs_missing_python_packages_writes_lock_and_triggers_reload(ctx, tmp_path: Path):
    calls: list[list[str]] = []
    reloaded = False

    async def on_changed() -> None:
        nonlocal reloaded
        reloaded = True

    async def runner(cmd, cwd, env):
        calls.append(list(cmd))
        if cmd[1] == "venv":
            py = Path(cmd[2]) / "bin" / "python"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("", encoding="utf-8")
        if cmd[1:3] == ["pip", "freeze"]:
            return 0, "biopython==1.84\nipykernel==6.29.5\n", ""
        return 0, "ok", ""

    _grant_network(ctx)
    ctx.classification = Classification.PUBLIC
    ctx.on_environment_changed = on_changed
    spec = make_install_packages_tool(runner=runner, which=lambda name: f"/usr/bin/{name}")
    res = await invoke(spec, {"packages": ["biopython"]}, ctx)
    assert not res.is_error
    data = json.loads(res.text())
    assert data["status"] == "installed"
    assert data["installed"] == ["biopython"]
    assert data["kernel_restarted"] is True
    assert reloaded is True
    assert data["env_lock_hash"] is not None
    assert (tmp_path / PROJECT_ENV_DIR / PROJECT_LOCK_FILE).is_file()
    # venv creation + pip install (with ipykernel) + pip freeze
    assert len(calls) == 3
    assert "ipykernel" in calls[1] and "biopython" in calls[1]


def test_project_environment_and_inventory_detect_bq_env(tmp_path: Path):
    from bioquorum.application.environment import package_inventory, project_environment

    env_dir = tmp_path / PROJECT_ENV_DIR
    py = env_dir / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    (env_dir / PROJECT_LOCK_FILE).write_text("biopython==1.84\n", encoding="utf-8")
    _make_fake_dist(env_dir / "lib" / "python3.12" / "site-packages", "biopython", "1.84")

    detected_py, lock = project_environment(tmp_path, use_pixi=False)
    assert detected_py == py
    assert lock is not None
    inv = package_inventory(tmp_path, use_pixi=False)
    assert inv["lock_hash"] == lock
    assert ("biopython", "1.84") in inv["packages"]


async def test_installs_only_missing_r_packages_via_pixi(ctx, tmp_path: Path):
    _make_fake_r_pkg(tmp_path, "ggplot2", "3.5.0")
    calls: list[list[str]] = []

    async def runner(cmd, cwd, env):
        calls.append(list(cmd))
        (cwd / "pixi.lock").write_text("version: 6\n", encoding="utf-8")
        return 0, "ok", ""

    _grant_network(ctx)
    ctx.classification = Classification.PUBLIC
    spec = make_install_packages_tool(runner=runner, which=lambda name: f"/usr/bin/{name}")
    res = await invoke(spec, {"packages": ["r-ggplot2", "DESeq2"], "language": "r"}, ctx)
    assert not res.is_error
    data = json.loads(res.text())
    assert data["already_installed"] == ["r-ggplot2"]
    assert data["installed"] == ["DESeq2"]
    assert (tmp_path / "pixi.toml").is_file()
    assert calls == [["/usr/bin/pixi", "add", "r-DESeq2"]]


async def test_refused_in_internal_project(ctx):
    _grant_network(ctx)
    ctx.classification = Classification.INTERNAL
    spec = make_install_packages_tool(which=lambda name: f"/usr/bin/{name}")
    res = await invoke(spec, {"packages": ["scipy"]}, ctx)
    assert res.is_error
    assert "cleared for 'public'" in res.text().lower()
