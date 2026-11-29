"""Tests for ``install_packages`` (ADR-054): validation, deduplication, isolation, and reload."""

from __future__ import annotations

import asyncio
import json
import sys
from importlib import metadata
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


_LOCK = (
    "version: 7\npackages:\n- conda: https://conda.anaconda.org/conda-forge/noarch/demo-1.0.conda\n"
)


def _ready_r(root: Path) -> None:
    prefix = root / ".pixi/envs/default"
    (prefix / "bin").mkdir(parents=True, exist_ok=True)
    (prefix / "bin/python").touch()
    (prefix / "bin/R").touch()
    spec = prefix / "share/jupyter/kernels/ir/kernel.json"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("{}")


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


async def test_skips_already_installed_python_packages_without_running_installer(
    ctx, tmp_path: Path
):
    env_dir = tmp_path / PROJECT_ENV_DIR
    py = env_dir / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    (env_dir / PROJECT_LOCK_FILE).write_text("scipy==1.14.0\n")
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


async def test_installs_missing_python_packages_writes_lock_and_triggers_reload(
    ctx, tmp_path: Path
):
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
        (cwd / "pixi.lock").write_text(_LOCK, encoding="utf-8")
        if cmd[1] == "install":
            _ready_r(cwd)
        return 0, "ok", ""

    _grant_network(ctx)
    ctx.classification = Classification.PUBLIC
    spec = make_install_packages_tool(runner=runner, which=lambda name: f"/usr/bin/{name}")
    res = await invoke(
        spec, {"packages": ["r-ggplot2", "bioconductor-deseq2"], "language": "r"}, ctx
    )
    assert not res.is_error
    data = json.loads(res.text())
    assert data["already_installed"] == ["r-ggplot2"]
    assert data["installed"] == ["bioconductor-deseq2"]
    assert (tmp_path / "pixi.toml").is_file()
    assert [cmd[1] for cmd in calls] == ["add", "install"]
    assert "--no-install" in calls[0] and "bioconductor-deseq2" in calls[0]
    assert "--locked" in calls[1] and "--no-config" in calls[1]


async def test_refused_in_internal_project(ctx):
    _grant_network(ctx)
    ctx.classification = Classification.INTERNAL
    spec = make_install_packages_tool(which=lambda name: f"/usr/bin/{name}")
    res = await invoke(spec, {"packages": ["scipy"]}, ctx)
    assert res.is_error
    assert "cleared for 'public'" in res.text().lower()


async def test_new_environment_installs_host_packages_and_all_constraints(ctx):
    from bioquorum.application.environment import project_environment

    commands = []

    async def run(cmd, cwd, env):
        commands.append(list(cmd))
        if cmd[1] == "venv":
            py = cwd / PROJECT_ENV_DIR / "bin/python"
            py.parent.mkdir(parents=True)
            py.touch()
        if cmd[1:3] == ["pip", "install"] and "missing-one" in cmd:
            return 1, "", "Unknown package"
        return 0, "ipykernel==1\n", ""

    ctx.classification = Classification.PUBLIC
    spec = make_install_packages_tool(runner=run, which=lambda _: "uv")
    first = await invoke(spec, {"packages": ["pydantic", "missing-one"]}, ctx)
    assert first.is_error
    assert {"--only-binary", ":all:", "ipykernel", "pydantic", "missing-one"} <= set(commands[1])
    assert project_environment(ctx.workdir, use_pixi=False) == (None, None)
    again = await invoke(spec, {"packages": ["replacement-package"]}, ctx)
    assert not again.is_error
    assert {"ipykernel", "replacement-package"} <= set(commands[-2])
    assert project_environment(ctx.workdir, use_pixi=False)[0] is not None


@pytest.mark.parametrize("required", ["pydantic>999", "pydantic[with-tests]"])
async def test_existing_name_cannot_satisfy_unmet_requirement(ctx, required):
    ctx.classification = Classification.PUBLIC
    assert metadata.version("pydantic")

    async def run(cmd, cwd, env):
        return 1, "", "Requested version could not be installed"

    tool = make_install_packages_tool(runner=run, which=lambda _: "uv")
    response = await invoke(tool, {"packages": [required]}, ctx)
    assert response.is_error


async def test_concurrent_installs_share_a_project_lock(ctx):
    ctx.classification = Classification.PUBLIC
    running = 0
    peak = 0

    async def run(cmd, cwd, env):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        if cmd[1] == "venv":
            py = cwd / PROJECT_ENV_DIR / "bin/python"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.touch()
        running -= 1
        return 0, "ipykernel==1\n", ""

    tool = make_install_packages_tool(runner=run, which=lambda _: "uv")
    results = await asyncio.gather(
        *(invoke(tool, {"packages": [name]}, ctx) for name in ("package-a", "package-b"))
    )
    assert all(not result.is_error for result in results)
    assert peak == 1


async def test_cancel_runner_reaps_process(monkeypatch, tmp_path):
    from bioquorum.tools.builtin.packages import _default_runner

    started = asyncio.Event()
    reaped = asyncio.Event()
    terminated = asyncio.Event()

    class Process:
        pid = 4321
        returncode = None

        async def communicate(self):
            started.set()
            await terminated.wait()
            return b"", b""

        def kill(self):
            self.returncode = -9
            terminated.set()

        async def wait(self):
            reaped.set()

    proc = Process()

    async def create(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    if sys.platform != "win32":
        monkeypatch.setattr("os.killpg", lambda *_: proc.kill())
    task = asyncio.create_task(_default_runner(["uv"], tmp_path, {}))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reaped.is_set()
    assert proc.returncode is not None


def test_auto_provisioned_pixi_is_available_to_kernel_and_permission_policy(tmp_path):
    from bioquorum.application import workspace
    from bioquorum.application.environment import package_inventory, project_environment
    from bioquorum.policy.permissions import PermissionRequest

    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    (tmp_path / "pixi.toml").touch()
    (tmp_path / "pixi.lock").write_text("locked")
    prefix = tmp_path / ".pixi/envs/default"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin/python").touch()
    (prefix / "bin/R").touch()
    spec = prefix / "share/jupyter/kernels/ir/kernel.json"
    spec.parent.mkdir(parents=True)
    spec.write_text("{}")

    assert project_environment(tmp_path, use_pixi=False)[0] == prefix / "bin/python"
    assert package_inventory(tmp_path, use_pixi=False)["r_available"]
    rules = workspace.default_permissions(ws, allow=[], servers=[])
    assert rules.lookup(PermissionRequest(PermissionClass.EXECUTE, "r", "S", ws.project_id))


@pytest.mark.parametrize("config_file", ["pixi.toml", ".pixi/config.toml"])
async def test_pixi_automation_accepts_only_binary_conda_configuration(ctx, config_file):
    ctx.classification = Classification.PUBLIC
    manifest = ctx.workdir / "pixi.toml"
    manifest.write_text(
        '[workspace]\nname = "test"\nchannels = ["conda-forge"]\nplatforms = ["linux-64"]\n'
    )
    selected = ctx.workdir / config_file
    selected.parent.mkdir(exist_ok=True)
    with selected.open("a") as f:
        f.write('\n[pypi-dependencies]\ndemo = "*"\n')
    calls = []

    async def runner(cmd, cwd, env):
        calls.append(cmd)
        return 0, "", ""

    tool = make_install_packages_tool(runner=runner, which=lambda _: "pixi")
    response = await invoke(tool, {"language": "r", "packages": ["rlang"]}, ctx)
    assert response.is_error
    assert not calls


async def test_r_install_exposes_tool_in_same_worker_turn(tmp_path, store, monkeypatch):
    from pydantic_ai import messages as pa
    from pydantic_ai.models.function import FunctionModel

    from bioquorum import tools
    from bioquorum.application import research, workspace
    from bioquorum.models import ModelClient, ModelsConfig, Router

    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    sid = workspace.start_session(ws, store, "R")
    cfg = ModelsConfig.from_dict(
        {"providers": {"openai": {}}, "roles": {"worker": "openai:fixture"}}
    )

    async def runner(cmd, cwd, env):
        (cwd / "pixi.lock").write_text(_LOCK)
        if cmd[1] == "add":
            return 0, "", ""
        prefix = cwd / ".pixi/envs/default"
        (prefix / "bin").mkdir(parents=True)
        (prefix / "bin/python").touch()
        (prefix / "bin/R").touch()
        spec = prefix / "share/jupyter/kernels/ir/kernel.json"
        spec.parent.mkdir(parents=True)
        spec.write_text("{}")
        return 0, "", ""

    install = make_install_packages_tool(runner=runner, which=lambda _: "pixi")
    monkeypatch.setattr(
        tools,
        "BUILTIN_TOOLS",
        tuple(install if t.name == install.name else t for t in tools.BUILTIN_TOOLS),
    )
    observed = []

    def script(history, info):
        observed.append([tool.name for tool in info.function_tools])
        if len(observed) == 1:
            return pa.ModelResponse(
                parts=[
                    pa.ToolCallPart("install_packages", {"language": "r", "packages": ["rlang"]})
                ]
            )
        return pa.ModelResponse(parts=[pa.TextPart(content="Ready")])

    result = await research.execute(
        ws,
        store,
        sid,
        "Prepare R",
        client=ModelClient(Router(cfg), store, factory=lambda _: FunctionModel(script)),
        permissions=lambda _: PermissionPolicy.allow_all(),
    )
    assert result.answer.text() == "Ready"
    assert "r_execute" not in observed[0]
    assert "r_execute" in observed[1]


async def test_interrupted_explicit_pixi_allows_repair_but_cannot_start_host_kernel(
    tmp_path, store
):
    from bioquorum.application import workspace
    from bioquorum.application.environment import project_environment
    from bioquorum.tools.builtin.packages import incomplete_install

    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    ws.config["kernel"] = {"pixi": True}
    incomplete_install(ws.root, "pixi").touch()
    with pytest.raises(ValueError, match="incomplete"):
        project_environment(ws.root, use_pixi=True)
    ctx = workspace.tool_context(ws, store, "S", PermissionPolicy.allow_all())
    with pytest.raises(ValueError, match="incomplete"):
        await ctx.require_kernels().get("S")


def test_auto_pixi_manifest_targets_host_only():
    import tomllib

    from bioquorum.tools.builtin.packages import _pixi_manifest_content

    doc = tomllib.loads(_pixi_manifest_content())
    assert len(doc.get("workspace", doc.get("project", {}))["platforms"]) == 1


async def test_satisfied_extra_uses_target_dependencies_without_restarting(ctx):
    env = ctx.workdir / PROJECT_ENV_DIR
    py = env / "bin/python"
    py.parent.mkdir(parents=True)
    py.touch()
    (env / PROJECT_LOCK_FILE).write_text("demo==1.0\nhelper==2.0\n")
    site = env / "lib/python3.12/site-packages"
    _make_fake_dist(site, "demo", "1.0")
    with (site / "demo-1.0.dist-info/METADATA").open("a") as meta:
        meta.write('Provides-Extra: stats\nRequires-Dist: helper>=2; extra == "stats"\n')
    _make_fake_dist(site, "helper", "2.0")
    ctx.classification = Classification.PUBLIC

    async def runner(*_):
        raise AssertionError("already satisfied")

    spec = make_install_packages_tool(runner=runner, which=lambda _: "uv")
    result = await invoke(spec, {"packages": ["demo[stats]>=1"]}, ctx)
    assert not result.is_error
    assert json.loads(result.text())["status"] == "already_installed"


async def test_research_kernel_holds_read_lock_against_environment_updates(tmp_path, store):
    from bioquorum.application import workspace
    from bioquorum.tools.builtin.packages import environment_lock

    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    ctx = workspace.tool_context(ws, store, "S", PermissionPolicy.allow_all())
    assert ctx.kernel_environment
    entered = asyncio.Event()
    finished = asyncio.Event()

    async def writer():
        entered.set()
        async with environment_lock(tmp_path).write_lock():
            finished.set()

    async with ctx.kernel_environment():
        task = asyncio.create_task(writer())
        await entered.wait()
        await asyncio.sleep(0.05)
        assert not finished.is_set()
    await asyncio.wait_for(task, 2)
    assert finished.is_set()


async def test_existing_python_pixi_can_add_r_kernel_without_changing_python_pin(ctx):
    ctx.classification = Classification.PUBLIC
    ws = ctx.workdir
    manifest = '[workspace]\nname="project"\nchannels=["conda-forge"]\nplatforms=["linux-64"]\n[dependencies]\npython="3.12.*"\nipykernel="*"\n'
    (ws / "pixi.toml").write_text(manifest)
    calls = []

    async def run(cmd, cwd, env):
        calls.append(cmd)
        (cwd / "pixi.lock").write_text(_LOCK)
        if cmd[1] == "install":
            _ready_r(cwd)
        return 0, "", ""

    spec = make_install_packages_tool(runner=run, which=lambda _: "pixi")
    result = await invoke(spec, {"language": "r", "packages": ["rlang"]}, ctx)
    assert not result.is_error
    assert "r-irkernel" in calls[0] and "r-rlang" in calls[0]
    assert "python" not in calls[0]


async def test_bad_solved_lock_leaves_prior_environment_intact(ctx):
    ctx.classification = Classification.PUBLIC
    ws = ctx.workdir
    (ws / "pixi.toml").write_text(
        '[workspace]\nname="test"\nchannels=["conda-forge"]\nplatforms=["linux-64"]\n'
    )
    (ws / "pixi.lock").write_text(_LOCK)
    calls = []

    async def run(cmd, cwd, env):
        calls.append(cmd)
        (cwd / "pixi.lock").write_text("packages: [{pypi: opaque}]\n")
        return 0, "", ""

    result = await invoke(
        make_install_packages_tool(runner=run, which=lambda _: "pixi"),
        {"language": "r", "packages": ["rlang"]},
        ctx,
    )
    assert result.is_error
    assert len(calls) == 1 and calls[0][1] == "add"
    assert (ws / "pixi.lock").read_text() == _LOCK


@pytest.mark.parametrize("interruption", ["failed", "cancelled"])
async def test_unavailable_r_tool_is_withdrawn_until_repaired(tmp_path, store, interruption):
    from bioquorum.application import research, workspace
    from bioquorum.policy.permissions import PermissionRequest
    from bioquorum.tools import default_registry

    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    (tmp_path / "pixi.toml").write_text(
        '[workspace]\nname="test"\nchannels=["conda-forge"]\nplatforms=["linux-64"]\n'
    )
    (tmp_path / "pixi.lock").write_text(_LOCK)
    _ready_r(tmp_path)
    policy = PermissionPolicy.allow_all()
    policy.revoke(PermissionClass.EXECUTE, "r")
    ctx = workspace.tool_context(ws, store, "S", policy)
    registry = default_registry(r_available=True)
    research.refresh_kernel_tools(ws, ctx, registry, policy)
    repairing = False

    async def run(cmd, cwd, env):
        if cmd[1] == "install" and not repairing:
            if interruption == "cancelled":
                raise asyncio.CancelledError
            return 1, "", "install interrupted"
        return 0, "", ""

    tool = make_install_packages_tool(runner=run, which=lambda _: "pixi")
    args = {"language": "r", "packages": ["rlang"]}
    if interruption == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await invoke(tool, args, ctx)
    else:
        assert (await invoke(tool, args, ctx)).is_error
    assert "r_execute" not in {entry["name"] for entry in registry.definitions()}

    repairing = True
    assert not (await invoke(tool, args, ctx)).is_error
    assert "r_execute" in {entry["name"] for entry in registry.definitions()}
    decision = await policy.decide(
        PermissionRequest(PermissionClass.EXECUTE, "r", "S", ws.project_id)
    )
    assert not decision.granted
