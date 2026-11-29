"""``install_packages``: install missing Python or R packages into a project-local isolated env (ADR-054).

Kernel code stays offline and cannot run ``pip install`` or ``install.packages()`` directly
(ADR-017). When an analysis needs additional scientific packages in a Public project, this
tool installs only the missing packages into the project's isolated environment (``.bq-env``
managed by ``uv`` for Python, or ``.pixi`` managed by ``pixi`` for R and pixi projects),
records the updated lock hash, and refreshes the session kernel so the next execution sees
the newly installed packages.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import signal
import sys
import tomllib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import yaml
from filelock import AsyncReadWriteLock
from packaging.requirements import Requirement
from packaging.version import InvalidVersion
from pydantic import BaseModel, Field, field_validator

from bioquorum.core.enums import Classification, PermissionClass, Trust
from bioquorum.core.hashing import env_lock_hash
from bioquorum.policy.secrets import redact
from bioquorum.runtime.r_environment import r_spec_path
from bioquorum.tools.context import ToolContext
from bioquorum.tools.spec import ToolResult, ToolSpec

PROJECT_ENV_DIR = ".bq-env"
PROJECT_LOCK_FILE = "requirements.lock"
MAX_PACKAGES = 20
_INSTALL_TIMEOUT = 600.0

# Safe package specifiers: standard package name + optional extras + optional version constraint.
# Explicitly disallows leading dashes (CLI flags), URLs, VCS refs, file paths, and whitespace.
_SAFE_SPEC = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
    r"(?:\[[A-Za-z0-9._,-]{1,64}\])?"
    r"(?:(?:==|!=|<=|>=|~=|===|<|>)[A-Za-z0-9._*+-]+(?:,(?:==|!=|<=|>=|~=|===|<|>)[A-Za-z0-9._*+-]+)*)?$"
)
_NAME_PREFIX = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
_PEP503_SEP = re.compile(r"[-_.]+")
_R_DESC_NAME = re.compile(r"^Package:[ \t]*([\w.]+)[ \t]*$", re.M)
_SECRET_ENV = re.compile(
    r"(^|_)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)($|_)", re.IGNORECASE
)

CommandRunner = Callable[[Sequence[str], Path, Mapping[str, str]], Awaitable[tuple[int, str, str]]]


class InstallPackagesArgs(BaseModel):
    packages: list[str] = Field(
        min_length=1,
        max_length=MAX_PACKAGES,
        description=(
            "List of package names (with optional version constraints, e.g. 'scipy', "
            "'biopython>=1.83', 'r-seurat', 'bioconductor-deseq2'). URLs and local paths are rejected."
        ),
    )
    language: Literal["python", "r"] = Field(
        default="python",
        description="Target kernel language: 'python' (default) or 'r'.",
    )

    @field_validator("packages")
    @classmethod
    def _validate_packages(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in values:
            spec = raw.strip()
            if not spec:
                raise ValueError("Package name must not be empty")
            if spec.startswith("-"):
                raise ValueError(f"Invalid package specifier (flag not allowed): {spec}")
            if "://" in spec or "@" in spec or "/" in spec or "\\" in spec:
                raise ValueError(
                    f"Only registry package names are allowed (no URLs or local paths): {spec}"
                )
            if not _SAFE_SPEC.match(spec):
                raise ValueError(f"Invalid package specifier: {spec}")
            cleaned.append(spec)
        return cleaned


def normalize_python_name(spec: str) -> str:
    match = _NAME_PREFIX.match(spec.strip())
    if not match:
        return spec.strip().lower()
    return _PEP503_SEP.sub("-", match.group(1)).lower()


def normalize_r_name(spec: str) -> str:
    match = _NAME_PREFIX.match(spec.strip())
    name = match.group(1).lower() if match else spec.strip().lower()
    for prefix in ("bioconductor-", "r-"):
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def project_env_python(root: Path) -> Path | None:
    env_dir = root / PROJECT_ENV_DIR
    for rel in ("bin/python", "Scripts/python.exe"):
        candidate = env_dir / rel
        if candidate.is_file():
            return candidate
    return None


def project_env_lock(root: Path) -> str | None:
    lock = root / PROJECT_ENV_DIR / PROJECT_LOCK_FILE
    if lock.is_file():
        return env_lock_hash(lock.read_bytes())
    return None


def _installed_python(root: Path, *, use_pixi: bool) -> dict[str, metadata.Distribution]:
    paths: list[Path] = []
    if use_pixi:
        prefix = root / ".pixi" / "envs" / "default"
        paths = [*prefix.glob("lib/python*/site-packages"), prefix / "Lib/site-packages"]
    else:
        env_dir = root / PROJECT_ENV_DIR
        if project_env_python(root) is not None:
            paths = [*env_dir.glob("lib/python*/site-packages"), env_dir / "Lib/site-packages"]
        else:
            # Before a project env exists, check the active host interpreter so we don't
            # create a redundant venv just for packages already present in the default env.
            return {
                normalize_python_name(d.metadata["Name"]): d
                for d in metadata.distributions()
                if d.metadata["Name"]
            }
    return {
        normalize_python_name(d.metadata["Name"]): d
        for d in metadata.distributions(path=[str(p) for p in paths])
        if d.metadata["Name"]
    }


def _installed_r(root: Path) -> dict[str, str]:
    prefix = root / ".pixi" / "envs" / "default"
    library = prefix / "lib" / "R" / "library"
    if not library.is_dir():
        return {}
    names: dict[str, str] = {}
    for desc in library.glob("*/DESCRIPTION"):
        try:
            if not desc.resolve().is_relative_to(prefix.resolve()):
                continue
            text = desc.read_text(encoding="utf-8", errors="replace")[:128_000]
        except OSError:
            continue
        match = _R_DESC_NAME.search(text)
        version = re.search(r"^Version:[ \t]*(\S+)[ \t]*$", text, re.M)
        if match and version:
            names[match.group(1).lower()] = version[1]
    return names


def _version_matches(req: Requirement, version: str | None) -> bool:
    if version is None:
        return False
    try:
        return not req.specifier or req.specifier.contains(version)
    except InvalidVersion:
        return False


def _python_satisfied(spec: str, distributions: dict[str, metadata.Distribution]) -> bool:
    requested = Requirement(spec)
    pending = [requested]
    checked = set()
    while pending:
        req = pending.pop()
        if req in checked:
            continue
        checked.add(req)
        dist = distributions.get(normalize_python_name(req.name))
        if dist is None or not _version_matches(req, dist.version):
            return False
        if not requested.extras:
            return True
        offered = {
            normalize_python_name(x) for x in (dist.metadata.get_all("Provides-Extra") or [])
        }
        if {normalize_python_name(x) for x in req.extras} - offered:
            return False
        for raw in dist.requires or []:
            dependency = Requirement(raw)
            if dependency.url:
                # Registry-only installation cannot attest an arbitrary direct URL.
                return False
            if not dependency.marker or any(
                dependency.marker.evaluate({"extra": extra}) for extra in ("", *req.extras)
            ):
                pending.append(dependency)
    return True


def environment_lock(root: Path) -> AsyncReadWriteLock:
    return AsyncReadWriteLock(root / ".bioquorum" / "packages.lock.db")


def incomplete_install(root: Path, backend: str) -> Path:
    return root / ".bioquorum" / f"{backend}-install-pending"


def _clean_env(outbound_proxy: str | None) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not _SECRET_ENV.search(k) and not k.startswith(("PIXI_", "UV_"))
    }
    if outbound_proxy:
        env["HTTP_PROXY"] = outbound_proxy
        env["HTTPS_PROXY"] = outbound_proxy
        env["http_proxy"] = outbound_proxy
        env["https_proxy"] = outbound_proxy
    return env


async def _default_runner(
    cmd: Sequence[str], cwd: Path, env: Mapping[str, str]
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        start_new_session=os.name == "posix",
        env=dict(env),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    pipes = asyncio.create_task(proc.communicate())
    try:
        out_b, err_b = await asyncio.wait_for(asyncio.shield(pipes), timeout=_INSTALL_TIMEOUT)
    except (TimeoutError, asyncio.CancelledError) as exc:
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        # Draining both pipes avoids waiting forever on a full stdout/stderr buffer.
        await asyncio.shield(pipes)
        await asyncio.shield(proc.wait())
        if isinstance(exc, asyncio.CancelledError):
            raise
        return 124, "", f"Package installation timed out after {int(_INSTALL_TIMEOUT)}s"
    return (
        proc.returncode or 0,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _pixi_manifest_content() -> str:
    arch = platform.machine().lower()
    if sys.platform == "darwin":
        target = "osx-arm64" if arch == "arm64" else "osx-64"
    elif sys.platform.startswith("linux") and arch in {"aarch64", "arm64"}:
        target = "linux-aarch64"
    elif sys.platform.startswith("linux") and arch in {"amd64", "x86_64"}:
        target = "linux-64"
    elif sys.platform == "win32" and arch in {"amd64", "x86_64"}:
        target = "win-64"
    else:
        raise ValueError("No supported conda platform for this host")
    return (
        "[project]\n"
        'name = "bioquorum-project"\n'
        'channels = ["conda-forge", "bioconda"]\n'
        f'platforms = ["{target}"]\n\n'
        "[dependencies]\n"
        'python = ">=3.12,<3.13"\n'
        'ipykernel = "*"\n'
        'r-base = "*"\n'
        'r-irkernel = "*"\n'
    )


def _check_conda_manifest(manifest: Path) -> set[str]:
    # pixi --no-config still reads project-local settings. Restrict automatic
    # installation to plain binary registry dependencies on the two public channels.
    if (manifest.parent / ".pixi/config.toml").exists() or manifest.is_symlink():
        raise ValueError("Automatic installation requires a plain binary conda project")
    data = tomllib.loads(manifest.read_text())
    project = data.get("workspace", data.get("project", {}))
    deps = data.get("dependencies", {})
    if (
        set(data) - {"project", "workspace", "dependencies"}
        or not isinstance(project, dict)
        or set(project)
        - {"name", "channels", "platforms", "version", "description", "authors", "license"}
        or not project.get("channels")
        or not all(c in ("conda-forge", "bioconda") for c in project["channels"])
        or not isinstance(deps, dict)
        or not all(
            isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9*.,><=!~+_-]+", v)
            for v in deps.values()
        )
    ):
        raise ValueError(
            "Automatic installation requires a binary conda manifest without source builds or PyPI dependencies"
        )

    return set(deps)


def _check_conda_lock(lock: Path) -> None:
    with lock.open("rb") as stream:
        data = yaml.safe_load(stream)

    def binary(row: object) -> bool:
        if not isinstance(row, dict):
            return False
        url = row.get("conda")
        return (
            isinstance(url, str)
            and re.fullmatch(
                r"https://conda\.anaconda\.org/(?:conda-forge|bioconda)/[\w-]+/[\w.+-]+(?:\.conda|\.tar\.bz2)",
                url,
            )
            is not None
        )

    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, list) or not packages or not all(binary(p) for p in packages):
        raise ValueError(
            "Automatic installation requires a lock containing only binary conda archives"
        )


def _format_pixi_spec(spec: str, language: Literal["python", "r"]) -> str:
    if language == "r":
        match = _NAME_PREFIX.match(spec)
        raw_name = match.group(1) if match else spec
        lower = raw_name.lower()
        if not lower.startswith(("r-", "bioconductor-")):
            return "r-" + spec
    return spec


def _target(args: InstallPackagesArgs, ctx: ToolContext) -> str:
    return f"packages:{args.language}"


def make_install_packages_tool(
    *,
    runner: CommandRunner | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> ToolSpec:
    run = runner or _default_runner

    async def handler(args: InstallPackagesArgs, ctx: ToolContext) -> ToolResult:
        root = ctx.workdir.resolve()
        state = root / ".bioquorum"
        state.mkdir(exist_ok=True)
        async with environment_lock(root).write_lock():
            backend = "pixi" if args.language == "r" or (root / "pixi.toml").is_file() else "uv"
            pending = incomplete_install(root, backend)
            try:
                return await install(args, ctx, root)
            finally:
                if pending.exists() and ctx.on_environment_changed is not None:
                    await asyncio.shield(ctx.on_environment_changed())

    async def install(args: InstallPackagesArgs, ctx: ToolContext, root: Path) -> ToolResult:
        use_pixi = args.language == "r" or (root / "pixi.toml").is_file()
        backend = "pixi" if use_pixi else "uv"
        pending = incomplete_install(root, backend)
        requested = list(dict.fromkeys(args.packages))
        if args.language == "r":
            versions = _installed_r(root)
            if any(Requirement(s).extras for s in requested):
                raise ValueError("Extras are supported only for Python packages")
            already = [
                s
                for s in requested
                if _version_matches(Requirement(s), versions.get(normalize_r_name(s)))
            ]
        else:
            if use_pixi and any(Requirement(s).extras for s in requested):
                raise ValueError(
                    "Python extras require a uv environment; this project uses binary conda packages"
                )
            distributions = _installed_python(root, use_pixi=use_pixi)
            already = [s for s in requested if _python_satisfied(s, distributions)]
        missing = [s for s in requested if s not in already]
        # A partially provisioned environment needs a solve, lock and kernel refresh
        # even if its package directories already contain the requested names.
        if pending.exists() or (
            not use_pixi and project_env_python(root) and not project_env_lock(root)
        ):
            already, missing = [], requested
        # Once we create a venv, host packages no longer participate in the solve.
        if missing and not use_pixi and project_env_python(root) is None:
            already, missing = [], requested

        need_r_kernel = args.language == "r" and r_spec_path(root / ".pixi/envs/default") is None
        if not missing and not need_r_kernel:
            active_lock = (
                env_lock_hash((root / "pixi.lock").read_bytes())
                if use_pixi and (root / "pixi.lock").is_file()
                else project_env_lock(root)
            )
            changed = active_lock != ctx.env_lock_hash and ctx.on_environment_changed is not None
            if changed and ctx.on_environment_changed:
                await ctx.on_environment_changed()
            payload = {
                "status": "already_installed",
                "language": args.language,
                "already_installed": already,
                "installed": [],
                "env_lock_hash": active_lock,
                "kernel_restarted": changed,
            }
            return ToolResult.text(json.dumps(payload, indent=2))

        env = _clean_env(ctx.outbound_proxy)

        # 2. Install into the project's isolated environment.
        if use_pixi:
            pixi = which("pixi")
            if not pixi:
                return ToolResult.text(
                    "pixi is required to install R packages or manage a pixi project environment, "
                    "but 'pixi' was not found on PATH.",
                    is_error=True,
                )
            manifest = root / "pixi.toml"
            lock_path = root / "pixi.lock"
            if manifest.is_symlink() or (root / ".pixi").is_symlink():
                raise ValueError("The pixi environment must be inside the project")
            if (root / ".pixi/config.toml").exists() or lock_path.is_symlink():
                raise ValueError("Automatic installation requires a plain binary conda project")
            # Resolve without touching the live manifest, lock or environment. Publish the
            # validated binary-only solve under the write lock before the locked install.
            with TemporaryDirectory(dir=pending.parent) as tmp:
                stage = Path(tmp)
                staged_manifest = stage / "pixi.toml"
                staged_lock = stage / "pixi.lock"
                staged_manifest.write_bytes(
                    manifest.read_bytes()
                    if manifest.exists()
                    else _pixi_manifest_content().encode()
                )
                declared = _check_conda_manifest(staged_manifest)
                if lock_path.exists():
                    _check_conda_lock(lock_path)
                    shutil.copyfile(lock_path, staged_lock)
                specs = [_format_pixi_spec(s, args.language) for s in missing]
                essentials = ["python", "ipykernel"]
                if args.language == "r":
                    essentials.extend(["r-base", "r-irkernel", "r-jsonlite"])
                specs.extend(
                    name for name in essentials if name not in declared and name not in specs
                )
                if specs:
                    rc, out, err = await run(
                        [
                            pixi,
                            "add",
                            "--no-config",
                            "--manifest-path",
                            str(staged_manifest),
                            "--no-install",
                            *specs,
                        ],
                        stage,
                        env,
                    )
                    if rc != 0:
                        detail = redact((err or out).strip())[-1200:]
                        return ToolResult.text(
                            f"pixi add failed (exit {rc}): {detail}", is_error=True
                        )
                elif not staged_lock.exists():
                    rc, out, err = await run(
                        [pixi, "lock", "--no-config", "--manifest-path", str(staged_manifest)],
                        stage,
                        env,
                    )
                    if rc != 0:
                        return ToolResult.text(
                            f"pixi lock failed (exit {rc}): {redact((err or out).strip())[-1200:]}",
                            is_error=True,
                        )
                _check_conda_manifest(staged_manifest)
                _check_conda_lock(staged_lock)
                pending.touch()
                staged_manifest.replace(manifest)
                staged_lock.replace(lock_path)
            rc, out, err = await run(
                [pixi, "install", "--no-config", "--manifest-path", str(manifest), "--locked"],
                root,
                env,
            )
            if rc != 0:
                detail = redact((err or out).strip())[-1200:]
                return ToolResult.text(f"pixi install failed (exit {rc}): {detail}", is_error=True)
            prefix = root / ".pixi/envs/default"
            if not any((prefix / name).is_file() for name in ("bin/python", "python.exe")) or (
                args.language == "r" and r_spec_path(prefix) is None
            ):
                return ToolResult.text(
                    "The requested project kernel is still unavailable after pixi install.",
                    is_error=True,
                )
            new_lock = env_lock_hash(lock_path.read_bytes())
            env_location = str(root / ".pixi")
        else:
            uv = which("uv")
            if not uv:
                return ToolResult.text(
                    "uv is required to provision a project-isolated Python environment, "
                    "but 'uv' was not found on PATH.",
                    is_error=True,
                )
            env_dir = root / PROJECT_ENV_DIR
            if env_dir.is_symlink() or (env_dir / PROJECT_LOCK_FILE).is_symlink():
                raise ValueError("The Python environment must be inside the project")
            py = project_env_python(root)
            pending.touch()
            if py is None:
                rc, out, err = await run(
                    [uv, "venv", str(env_dir), "--python", sys.executable, "--no-config"], root, env
                )
                if rc != 0:
                    detail = redact((err or out).strip())[-1200:]
                    return ToolResult.text(
                        f"Failed to create project environment (exit {rc}): {detail}",
                        is_error=True,
                    )
                py = project_env_python(root) or (env_dir / "bin" / "python")
            to_install = list(dict.fromkeys(["ipykernel", *requested]))
            rc, out, err = await run(
                [
                    uv,
                    "pip",
                    "install",
                    "--python",
                    str(py),
                    "--no-config",
                    "--no-sources",
                    "--only-binary",
                    ":all:",
                    *to_install,
                ],
                root,
                env,
            )
            if rc != 0:
                detail = redact((err or out).strip())[-1200:]
                return ToolResult.text(
                    f"uv pip install failed (exit {rc}): {detail}", is_error=True
                )
            extras = [s for s in requested if Requirement(s).extras]
            if extras:
                resolved = _installed_python(root, use_pixi=False)
                if not all(_python_satisfied(s, resolved) for s in extras):
                    return ToolResult.text(
                        "The installed packages do not provide the requested extras and dependencies.",
                        is_error=True,
                    )
            rc_freeze, freeze_out, freeze_err = await run(
                [uv, "pip", "freeze", "--python", str(py), "--no-config"], root, env
            )
            if rc_freeze != 0:
                detail = redact((freeze_err or freeze_out).strip())[-1200:]
                return ToolResult.text(
                    f"Failed to freeze project environment (exit {rc_freeze}): {detail}",
                    is_error=True,
                )
            lock_bytes = ("\n".join(sorted(freeze_out.splitlines())) + "\n").encode("utf-8")
            (env_dir / PROJECT_LOCK_FILE).write_bytes(lock_bytes)
            new_lock = env_lock_hash(lock_bytes)
            env_location = str(env_dir)

        pending.unlink()
        # 3. Update context lock hash and refresh the session kernel.
        ctx.env_lock_hash = new_lock
        restarted = False
        if ctx.on_environment_changed is not None:
            await ctx.on_environment_changed()
            restarted = True
        elif ctx.kernels is not None and ctx.session_id is not None:
            await ctx.kernels.shutdown(ctx.session_id)
            restarted = True

        payload = {
            "status": "installed",
            "language": args.language,
            "installed": missing,
            "already_installed": already,
            "environment": env_location,
            "env_lock_hash": new_lock,
            "kernel_restarted": restarted,
        }
        return ToolResult.text(json.dumps(payload, indent=2))

    return ToolSpec(
        name="install_packages",
        description=(
            "Install missing Python or R packages into this project's isolated environment "
            "(ADR-054). Already-installed packages are automatically skipped without reinstalling. "
            "After installation, the session kernel restarts so the next execution can import "
            "the new packages."
        ),
        args_model=InstallPackagesArgs,
        handler=handler,
        permission=PermissionClass.NETWORK,
        output_trust=Trust.UNTRUSTED,
        classification_floor=Classification.PUBLIC,
        target=_target,
    )


INSTALL_PACKAGES = make_install_packages_tool()
