"""Single-request worker for preconfigured public GPU structure jobs (ADR-060)."""

import base64
import contextlib
import datetime as dt
import fcntl
import getpass
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from bioquorum.core.compute import (
    MAX_INLINE_BYTES,
    OUTPUTS,
    TERMINAL,
    ComputeSpec,
    Label,
    WorkerReply,
)
from bioquorum.core.hashing import canonical_json, sha256_bytes, sha256_file, sha256_stream
from bioquorum.core.refs import Sha256

MAX_FILE = MAX_INLINE_BYTES
JobId = Annotated[str, Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")]
NODE = [sys.executable, "-m", "bioquorum.runtime.compute_worker_service"]
PROBE_SCRIPT = (
    "set -eu; test -x /usr/local/bin/bq-predict; test -r /bq/weights; "
    'for dev in /sys/class/net/*; do test "${dev##*/}" = lo; done; '
    "exec nvidia-smi --query-gpu=uuid,name,driver_version --format=csv,noheader"
)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spool: Path
    model: Label
    image: Path
    image_sha256: Sha256
    weights: Path
    weights_sha256: Sha256
    partition: Label | None = None
    max_timeout_s: int = Field(default=3600, ge=1, le=86400)
    memory_mb: int = Field(default=8192, ge=512, le=1048576)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    protocol: Literal[1]
    backend: Literal["local", "ssh", "slurm"]
    action: Literal["probe", "prepare", "start", "submit", "inspect", "collect", "cancel"]
    job_id: JobId
    fingerprint: Sha256
    payload: dict


def settings() -> Settings:
    path = Path.home() / ".bioquorum" / "compute-worker.toml"
    data = Settings.model_validate(tomllib.loads(path.read_text()))
    for item in (data.spool, data.image, data.weights):
        if not item.is_absolute() or any(c in str(item) for c in (":", ",", "\n")):
            raise ValueError("Require absolute paths suitable for single-file bind mounts")
    return data


def command(
    args: list[str], *, timeout: int = 12, stdin: bytes | None = None, capture: bool = True
) -> str:
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(Path.home()),
        "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}",
        "LC_ALL": "C",
    }
    proc = subprocess.run(
        args,
        input=stdin if stdin is not None else b"",
        cwd="/",
        env=env,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=True,
    )
    return (proc.stdout or b"").decode().strip()


def sync_directory(path: Path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_bytes(path: Path, data: bytes):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
            sync_directory(path.parent)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def atomic(path: Path, data: dict):
    atomic_bytes(path, canonical_json(data))


def validate_model(cfg: Settings, spec: ComputeSpec):
    if (
        spec.model != cfg.model
        or spec.weights_sha256 != cfg.weights_sha256
        or spec.timeout_s > cfg.max_timeout_s
    ):
        raise ValueError("Unconfigured model or deadline")


def container(cfg: Settings, root: Path | None = None) -> list[str]:
    if sha256_file(cfg.image) != cfg.image_sha256 or sha256_file(cfg.weights) != cfg.weights_sha256:
        raise ValueError("Local image or weights changed")
    args = [
        "apptainer",
        "exec",
        "--containall",
        "--cleanenv",
        "--no-home",
        "--no-eval",
        "--no-privs",
        "--no-mount",
        "hostfs,cwd,bind-paths",
        "--net",
        "--network",
        "none",
        "--nv",
        "--pwd",
        "/",
        "--bind",
        f"{cfg.weights}:/bq/weights:ro",
    ]
    if root:
        args.extend(
            ["--bind", f"{root}/inputs:/bq/input:ro", "--bind", f"{root}/outputs:/bq/output:rw"]
        )
    return [*args, str(cfg.image)]


def hardware(args: list[str]) -> str:
    observed = command([*args, "/bin/sh", "-c", PROBE_SCRIPT], timeout=25)
    if not re.fullmatch(r"GPU-[0-9a-fA-F-]+, [^,\n]{1,96}, [0-9.]+", observed):
        raise ValueError("Expected exactly one visible NVIDIA GPU and driver")
    return sha256_bytes(observed.encode())


def missing_prerequisites(cfg: Settings, req: Request) -> list[str]:
    missing = []
    if not cfg.weights.is_file():
        missing.append("weights_file")
    if not cfg.image.is_file():
        missing.append("image_file")
    if req.backend == "slurm":
        if not cfg.partition:
            missing.append("slurm_partition")
        commands = ("srun", "sbatch", "scancel", "squeue", "sacct")
    else:
        commands = ("apptainer", "systemctl", "systemd-run")
    missing.extend(
        tool for tool in commands if not shutil.which(tool, path="/usr/local/bin:/usr/bin:/bin")
    )
    return missing


def probe(cfg: Settings, request: Request, spec: ComputeSpec):
    validate_model(cfg, spec)
    if request.backend == "slurm":
        if not cfg.partition:
            raise ValueError("No Slurm partition configured")
        observed = command(
            [
                "srun",
                "--immediate=3",
                "--time=1",
                "--ntasks=1",
                "--gpus=1",
                f"--partition={cfg.partition}",
                *NODE,
                "--node-probe",
            ],
            timeout=30,
        )
        if not re.fullmatch(r"[0-9a-f]{64}", observed):
            raise ValueError("No compute node environment confirmation")
    else:
        command(["systemctl", "--user", "show-environment"], capture=False)
        hardware(container(cfg))


def inputs(spec: ComputeSpec, blobs: dict) -> dict[str, bytes]:
    if set(blobs) != set(spec.inputs.values()):
        raise ValueError("Input manifest mismatch")
    result = {}
    for name, digest in spec.inputs.items():
        data = base64.b64decode(blobs[digest], validate=True)
        if not (0 < len(data) <= MAX_FILE) or sha256_bytes(data) != digest:
            raise ValueError("Invalid input digest or size")
        result[name] = data
    return result


def outputs(directory: Path, published: dict | None = None) -> dict:
    data = {}
    for name in sorted(OUTPUTS):
        fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
                raise ValueError("Invalid output entry")
            if info.st_size > MAX_FILE:
                frozen = (published or {}).get(name)
                if frozen is not None:
                    if frozen["size"] != info.st_size:
                        raise ValueError("Published remote output size changed")
                    data[name] = frozen
                    continue
                digest = sha256_stream(stream)
                final = os.fstat(fd)
                if (info.st_size, info.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
                    raise ValueError("Remote output changed during hashing")
                data[name] = {
                    "sha256": digest,
                    "size": info.st_size,
                    "retrieval": "authorized_worker_spool",
                }
                continue
            raw = stream.read(MAX_FILE + 1)
            if not (0 < len(raw) <= MAX_FILE):
                raise ValueError("Unsupported output size")
            data[name] = {
                "sha256": sha256_bytes(raw),
                "size": len(raw),
                "content": base64.b64encode(raw).decode(),
            }
    return data


def node_run(cfg: Settings, job_id: str) -> int:
    root = cfg.spool / job_id
    record = json.loads((root / "request.json").read_bytes())
    spec = ComputeSpec.model_validate(record["spec"])
    validate_model(cfg, spec)
    if cfg.image_sha256 != record["image"] or spec.fingerprint != record["fingerprint"]:
        raise ValueError("Job or image changed")
    for name, digest in spec.inputs.items():
        if sha256_file(root / "inputs" / name) != digest:
            raise ValueError("Staged input changed")
    args = container(cfg, root)
    device = hardware(args)
    command([*args, "/usr/local/bin/bq-predict"], timeout=spec.timeout_s, capture=False)
    products = outputs(root / "outputs")
    manifest = {name: item["sha256"] for name, item in products.items()}
    remote = {k: v for k, v in products.items() if "retrieval" in v}
    atomic(
        root / "output.json",
        {"hardware": device, "software": cfg.image_sha256, "hashes": manifest, "remote": remote},
    )
    return 0


def dispatch(cfg: Settings, req: Request, spec: ComputeSpec, root: Path):
    name = "bq-" + req.job_id
    launch = [*NODE, "--node-run", req.job_id]
    if req.backend == "slurm":
        if not cfg.partition:
            raise ValueError("No Slurm partition configured")
        launch = ["/usr/bin/timeout", "--kill-after=1", str(spec.timeout_s), *launch]
        script = ("#!/bin/sh\nexec " + shlex.join(launch) + "\n").encode()
        raw = command(
            [
                "sbatch",
                "--parsable",
                "--export=NIL",
                "--no-requeue",
                "--output=/dev/null",
                "--error=/dev/null",
                "--ntasks=1",
                "--gpus=1",
                f"--partition={cfg.partition}",
                f"--mem={cfg.memory_mb}",
                f"--time={math.ceil(spec.timeout_s / 60)}",
                f"--job-name={name.lower()}",
            ],
            stdin=script,
        )
        if re.fullmatch(r"[0-9]+(?:;[A-Za-z0-9_.-]+)?", raw):
            atomic(root / "scheduler.json", {"id": raw.split(";")[0]})
    else:
        command(
            [
                "systemd-run",
                "--user",
                "--quiet",
                "--service-type=exec",
                f"--unit={name}",
                "--property=RemainAfterExit=yes",
                "--property=KillMode=control-group",
                "--property=TimeoutStopSec=5",
                f"--property=RuntimeMaxSec={spec.timeout_s}",
                f"--property=MemoryMax={cfg.memory_mb}M",
                "--property=TasksMax=512",
                "--property=StandardOutput=null",
                "--property=StandardError=null",
                *launch,
            ]
        )


STATES = {
    "PENDING": "queued",
    "CONFIGURING": "queued",
    "RUNNING": "running",
    "COMPLETING": "running",
    "COMPLETED": "completed",
    "CANCELLED": "cancelled",
    "TIMEOUT": "timed_out",
    "PREEMPTED": "preempted",
    "FAILED": "failed",
    "NODE_FAIL": "failed",
    "OUT_OF_MEMORY": "failed",
    "BOOT_FAIL": "failed",
    "DEADLINE": "timed_out",
}


def slurm_rows(raw: str, name: str) -> set[tuple[str, str]]:
    results = set()
    for line in raw.splitlines():
        fields = line.split("|")
        if (
            len(fields) in (3, 4)
            and fields[1].casefold() == name.casefold()
            and re.fullmatch(r"[0-9]+", fields[0])
        ):
            state = fields[2].split(" ")[0].rstrip("+")
            mapped = STATES.get(state, "unknown")
            if mapped == "failed" and fields[3:] == ["124:0"]:
                mapped = "timed_out"
            results.add((fields[0], mapped))
    return results


def observe(req: Request, root: Path, record: dict) -> tuple[str, str | None]:
    name = "bq-" + req.job_id
    if req.backend == "slurm":
        raw = command(
            ["squeue", "--noheader", "--me", f"--name={name.lower()},{name}", "--format=%i|%j|%T"]
        )
        rows = slurm_rows(raw, name)
        if not rows:
            raw = command(
                [
                    "sacct",
                    "-nXP",
                    "--user",
                    getpass.getuser(),
                    "--name",
                    name.lower(),
                    "--starttime",
                    record["date"],
                    "--format=JobIDRaw,JobName%64,State,ExitCode",
                ]
            )
            rows = slurm_rows(raw, name)
        if len(rows) == 1:
            remote, state = rows.pop()
            receipt = root / "scheduler.json"
            if receipt.exists() and json.loads(receipt.read_bytes())["id"] != remote:
                return "unknown", None
            return state, remote
        return "unknown", None

    if (root / "output.json").is_file():
        return "completed", name
    raw = command(
        [
            "systemctl",
            "--user",
            "show",
            name + ".service",
            "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus",
        ]
    )
    info = dict(line.split("=", 1) for line in raw.splitlines())
    if info.get("ActiveState") == "inactive" and (root / "stop-confirmed.json").is_file():
        return ("completed" if (root / "output.json").exists() else "cancelled"), name
    if info.get("LoadState") != "loaded":
        return "unknown", None
    if info["Result"] == "timeout" or (
        info["ActiveState"] == "failed" and info.get("ExecMainStatus") == "124"
    ):
        return "timed_out", name
    if info["ActiveState"] == "failed":
        return "failed", name
    if info["SubState"] == "exited" and info["Result"] == "success":
        return "completed", name
    if info["ActiveState"] in ("active", "activating", "deactivating"):
        return "running", name
    return "unknown", None


def open_staging_slot(spool: Path, root: Path, identity: dict):
    """Publish a new job directory together with its durable pre-dispatch identity."""
    spool.mkdir(mode=0o700, exist_ok=True, parents=True)
    sync_directory(spool.parent)
    with (spool / "prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if root.exists():
            return
        with TemporaryDirectory(prefix=".preparing-", dir=spool) as tmp:
            slot = Path(tmp) / "slot"
            slot.mkdir(mode=0o700)
            atomic(slot / "staging.json", identity)
            slot.rename(root)
            sync_directory(spool)


def save_preparation(
    root: Path, cfg: Settings, req: Request, spec: ComputeSpec, content: dict[str, bytes]
):
    """Publish the request only after its inputs are durable, under the job lock."""
    (root / "inputs").mkdir(exist_ok=True)
    (root / "outputs").mkdir(exist_ok=True)
    for name, data in content.items():
        atomic_bytes(root / "inputs" / name, data)
    date = (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=1)).isoformat()
    atomic(
        root / "request.json",
        {
            "job_id": req.job_id,
            "fingerprint": req.fingerprint,
            "spec": spec.model_dump(),
            "image": cfg.image_sha256,
            "date": date,
            "backend": req.backend,
            "prepare_before_dispatch": True,
        },
    )


def start_prepared(cfg: Settings, req: Request, root: Path, record: dict):
    """After the durable intent, every later request must reconcile with the scheduler."""
    frozen = ComputeSpec.model_validate(record["spec"])
    validate_model(cfg, frozen)
    if record["image"] != cfg.image_sha256 or frozen.fingerprint != req.fingerprint:
        raise ValueError("Prepared job or configured image changed")
    for name, digest in frozen.inputs.items():
        if sha256_file(root / "inputs" / name) != digest:
            raise ValueError("Prepared input changed")
    atomic(root / "dispatching.json", {"job_id": req.job_id, "fingerprint": req.fingerprint})
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        dispatch(cfg, req, frozen, root)


def retired_receipt(root: Path, req: Request) -> dict:
    receipt = json.loads((root / "retired.json").read_bytes())
    if any(receipt.get(key) != getattr(req, key) for key in ("job_id", "fingerprint", "backend")):
        raise ValueError("Retired submission identity conflict")
    return {
        "job_id": req.job_id,
        "fingerprint": req.fingerprint,
        "state": "cancelled",
        "preparation": "retired_by_operator",
    }


def confirm_unsubmitted(cfg: Settings, backend: str, job_id: str, spec_path: Path) -> dict:
    """Fence a legacy partial slot after the worker operator has verified scheduler history."""
    spec = ComputeSpec.model_validate_json(spec_path.read_bytes())
    req = Request.model_validate(
        dict(
            protocol=1,
            backend=backend,
            action="cancel",
            payload={},
            job_id=job_id,
            fingerprint=spec.fingerprint,
        )
    )
    root = cfg.spool / req.job_id
    if root.is_symlink() or not root.is_dir():
        raise ValueError("No existing job directory to retire")
    with (root / "reconcile.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (root / "retired.json").exists():
            return retired_receipt(root, req)
        allowed = {"inputs", "outputs", "reconcile.lock"}
        if any(item.name not in allowed or item.is_symlink() for item in root.iterdir()):
            raise ValueError("Job history requires onsite investigation")
        out = root / "outputs"
        if out.exists() and any(out.iterdir()):
            raise ValueError("Output evidence requires onsite investigation")
        staged = root / "inputs"
        if staged.exists():
            expected_files = {staged / name: digest for name, digest in spec.inputs.items()}
            for item in staged.iterdir():
                expected = expected_files.get(item)
                if (
                    not expected
                    or not stat.S_ISREG(item.lstat().st_mode)
                    or expected != sha256_file(item)
                ):
                    raise ValueError("Staged inputs differ from the operator's frozen request")
        atomic(
            root / "retired.json",
            {
                "job_id": req.job_id,
                "fingerprint": req.fingerprint,
                "backend": req.backend,
                "confirmed_at": dt.datetime.now(dt.UTC).isoformat(),
            },
        )
        return retired_receipt(root, req)


def handle(cfg: Settings, req: Request) -> dict:
    root = cfg.spool / req.job_id
    identity = {"job_id": req.job_id, "fingerprint": req.fingerprint}
    spec = None
    content = {}
    if req.action in ("submit", "prepare", "probe"):
        spec = ComputeSpec.model_validate(req.payload["spec"])
        expected = {"spec"} if req.action == "probe" else {"spec", "blobs"}
        if set(req.payload) != expected or spec.fingerprint != req.fingerprint:
            raise ValueError("Invalid job manifest")
        if req.action == "probe":
            missing = missing_prerequisites(cfg, req)
            if not missing:
                try:
                    probe(cfg, req, spec)
                except (ValueError, OSError, subprocess.SubprocessError):
                    missing.append("model_gpu_or_isolation_probe")
            return {
                **identity,
                "ready": not missing,
                "offline": not missing,
                "missing": missing,
                "prepare_before_dispatch": True,
            }
        validate_model(cfg, spec)
        content = inputs(spec, req.payload["blobs"])
        open_staging_slot(cfg.spool, root, {**identity, "backend": req.backend})
    elif req.payload:
        raise ValueError("Unexpected action payload")
    elif not root.is_dir():
        return {**identity, "state": "unknown"}

    with (root / "reconcile.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (root / "retired.json").exists():
            return retired_receipt(root, req)
        request_path = root / "request.json"
        dispatched = root / "dispatching.json"
        terminal = root / "terminal.json"
        cancelled = {**identity, "state": "cancelled", "preparation": "cancelled"}
        if not request_path.is_file():
            staging = root / "staging.json"
            if not staging.is_file():
                return {**identity, "state": "unknown"}
            if json.loads(staging.read_bytes()) != {**identity, "backend": req.backend}:
                raise ValueError("Staged submission identity conflict")
            if terminal.exists():
                if json.loads(terminal.read_bytes()) == cancelled:
                    return cancelled
                return {**identity, "state": "unknown"}
            evidence = ("dispatching.json", "scheduler.json", "output.json", "stop-confirmed.json")
            out = root / "outputs"
            if any((root / name).exists() for name in evidence) or (
                out.exists() and any(out.iterdir())
            ):
                return {**identity, "state": "unknown"}
            if req.action == "cancel":
                atomic(terminal, cancelled)
                return cancelled
            if spec is None:
                return {**identity, "state": "unknown", "preparation": "staging"}
            save_preparation(root, cfg, req, spec, content)
        record = json.loads(request_path.read_bytes())
        if (
            record["fingerprint"] != req.fingerprint
            or record["backend"] != req.backend
            or record["job_id"] != req.job_id
        ):
            raise ValueError("Submission identity conflict")
        if (
            record.get("prepare_before_dispatch") is True
            and not dispatched.exists()
            and not terminal.exists()
        ):
            if req.action == "cancel":
                atomic(terminal, cancelled)
            elif req.action in ("start", "submit"):
                start_prepared(cfg, req, root, record)
            else:
                return {**identity, "state": "unknown", "preparation": "ready"}
        return reconcile(req, root, record, identity)


def reconcile(req: Request, root: Path, record: dict, identity: dict) -> dict:
    saved = root / "terminal.json"
    if saved.is_file():
        reply = json.loads(saved.read_bytes())
    else:
        try:
            state, remote_id = observe(req, root, record)
            if req.action == "cancel" and state in ("queued", "running") and remote_id:
                if req.backend == "slurm":
                    command(["scancel", remote_id])
                else:
                    command(["systemctl", "--user", "stop", remote_id + ".service"])
                    atomic(root / "stop-confirmed.json", {"id": remote_id})
                state, remote_id = observe(req, root, record)
        except (ValueError, OSError, subprocess.SubprocessError):
            state, remote_id = "unknown", None
        reply = {**identity, "state": state, "remote_id": remote_id}
        if state in TERMINAL and remote_id:
            if state == "completed" and not (root / "output.json").exists():
                reply["state"] = "unknown"
            else:
                atomic(saved, reply)
    if req.action == "collect" and reply["state"] == "completed":
        manifest = json.loads((root / "output.json").read_bytes())
        blobs = outputs(root / "outputs", manifest.get("remote"))
        if {k: v["sha256"] for k, v in blobs.items()} != manifest["hashes"]:
            raise ValueError("Published outputs changed")
        reply.update(hardware=manifest["hardware"], software=manifest["software"], outputs=blobs)
    return WorkerReply.model_validate(reply).model_dump(exclude_none=True)


def main() -> int:
    prior_mask = os.umask(0o077)
    try:
        if len(sys.argv) == 5 and sys.argv[1] == "--confirm-unsubmitted":
            print(
                json.dumps(
                    confirm_unsubmitted(settings(), sys.argv[2], sys.argv[3], Path(sys.argv[4]))
                )
            )
        elif sys.argv[1:] == ["--node-probe"]:
            print(hardware(container(settings())))
        elif (
            len(sys.argv) == 3
            and sys.argv[1] == "--node-run"
            and re.fullmatch(r"[0-7][0-9A-HJKMNP-TV-Z]{25}", sys.argv[2])
        ):
            return node_run(settings(), sys.argv[2])
        elif len(sys.argv) == 1:
            raw = sys.stdin.buffer.read(12 * 1024 * 1024 + 1)
            if len(raw) > 12 * 1024 * 1024:
                raise ValueError("Request too large")
            req = Request.model_validate_json(raw)
            try:
                cfg = settings()
            except (OSError, ValueError):
                if req.action != "probe":
                    return 1
                print(
                    json.dumps(
                        {
                            "job_id": req.job_id,
                            "fingerprint": req.fingerprint,
                            "ready": False,
                            "offline": False,
                            "missing": ["worker_configuration"],
                        }
                    )
                )
                return 0
            print(json.dumps(handle(cfg, req)))
        else:
            return 2
    except subprocess.TimeoutExpired:
        return 124
    except Exception:
        return 1
    finally:
        os.umask(prior_mask)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
