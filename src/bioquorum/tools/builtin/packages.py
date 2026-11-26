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
import re
import shutil
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from bioquorum.core.enums import Classification, PermissionClass, Trust
from bioquorum.core.hashing import env_lock_hash
from bioquorum.policy.secrets import redact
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

CommandRunner = Callable[
    [Sequence[str], Path, Mapping[str, str]], Awaitable[tuple[int, str, str]]
]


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


def _installed_python_names(root: Path, *, use_pixi: bool) -> set[str]:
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
                normalize_python_name(d.metadata["Name"])
                for d in metadata.distributions()
                if d.metadata["Name"]
            }
    if not paths:
        return set()
    return {
        normalize_python_name(d.metadata["Name"])
        for d in metadata.distributions(path=[str(p) for p in paths])
        if d.metadata["Name"]
    }


def _installed_r_names(root: Path) -> set[str]:
    prefix = root / ".pixi" / "envs" / "default"
    library = prefix / "lib" / "R" / "library"
    if not library.is_dir():
        return set()
    names: set[str] = set()
    for desc in library.glob("*/DESCRIPTION"):
        try:
            if not desc.resolve().is_relative_to(prefix.resolve()):
                continue
            text = desc.read_text(encoding="utf-8", errors="replace")[:128_000]
        except OSError:
            continue
        match = _R_DESC_NAME.search(text)
        if match:
            names.add(match.group(1).lower())
    return names


def _clean_env(outbound_proxy: str | None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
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
        env=dict(env),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=_INSTALL_TIMEOUT)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"Package installation timed out after {int(_INSTALL_TIMEOUT)}s"
    return (
        proc.returncode or 0,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _pixi_manifest_content() -> str:
    return (
        "[project]\n"
        'name = "bioquorum-project"\n'
        'channels = ["conda-forge", "bioconda"]\n'
        'platforms = ["osx-arm64", "osx-64", "linux-64", "linux-aarch64", "win-64"]\n\n'
        "[dependencies]\n"
        'python = ">=3.12,<3.13"\n'
        'ipykernel = "*"\n'
        'r-base = "*"\n'
        'r-irkernel = "*"\n'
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
        use_pixi = args.language == "r" or (root / "pixi.toml").is_file()

        # 1. Deduplicate against packages already installed in the target environment.
        installed = (
            _installed_r_names(root)
            if args.language == "r"
            else _installed_python_names(root, use_pixi=use_pixi)
        )
        already: list[str] = []
        missing: list[str] = []
        seen_missing: set[str] = set()
        for spec in args.packages:
            norm = (
                normalize_r_name(spec)
                if args.language == "r"
                else normalize_python_name(spec)
            )
            if norm in installed:
                already.append(spec)
            elif norm not in seen_missing:
                seen_missing.add(norm)
                missing.append(spec)

        if not missing:
            payload = {
                "status": "already_installed",
                "language": args.language,
                "already_installed": already,
                "installed": [],
                "env_lock_hash": ctx.env_lock_hash,
                "kernel_restarted": False,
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
            if not manifest.is_file():
                manifest.write_text(_pixi_manifest_content(), encoding="utf-8")
            pixi_specs = [_format_pixi_spec(s, args.language) for s in missing]
            rc, out, err = await run([pixi, "add", *pixi_specs], root, env)
            if rc != 0:
                detail = redact((err or out).strip())[-1200:]
                return ToolResult.text(
                    f"pixi add failed (exit {rc}): {detail}", is_error=True
                )
            lock_path = root / "pixi.lock"
            new_lock = env_lock_hash(lock_path.read_bytes()) if lock_path.is_file() else None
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
            py = project_env_python(root)
            created = False
            if py is None:
                rc, out, err = await run(
                    [uv, "venv", str(env_dir), "--python", sys.executable], root, env
                )
                if rc != 0:
                    detail = redact((err or out).strip())[-1200:]
                    return ToolResult.text(
                        f"Failed to create project environment (exit {rc}): {detail}",
                        is_error=True,
                    )
                created = True
                py = project_env_python(root) or (env_dir / "bin" / "python")
            to_install = ["ipykernel", *missing] if created else list(missing)
            rc, out, err = await run(
                [uv, "pip", "install", "--python", str(py), *to_install], root, env
            )
            if rc != 0:
                detail = redact((err or out).strip())[-1200:]
                return ToolResult.text(
                    f"uv pip install failed (exit {rc}): {detail}", is_error=True
                )
            rc_freeze, freeze_out, freeze_err = await run(
                [uv, "pip", "freeze", "--python", str(py)], root, env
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
