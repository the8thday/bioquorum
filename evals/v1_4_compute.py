"""Replay the public-protein compute CLI in fresh processes without a GPU or an SSH target."""

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import uvicorn

from bioquorum.application import artifacts, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_bytes, sha256_file
from bioquorum.runtime import compute_worker_service as worker
from bioquorum.server.app import create_app

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "examples/v11/data/1N8Z.fasta"
MODEL = "transport-fixture-v1"
WEIGHTS = b"Fixture identifier. No model weights.\n"
IMAGE = b"Fixture identifier. No prediction software.\n"
CONFIDENCE = b'{"fixture":true,"predicted":false,"confidence":null}\n'


def fixture_structure() -> bytes:
    fields = [
        "group_PDB",
        "id",
        "type_symbol",
        "label_atom_id",
        "label_alt_id",
        "label_comp_id",
        "label_asym_id",
        "label_entity_id",
        "label_seq_id",
        "pdbx_PDB_ins_code",
        "Cartn_x",
        "Cartn_y",
        "Cartn_z",
        "occupancy",
        "B_iso_or_equiv",
        "auth_seq_id",
        "auth_comp_id",
        "auth_asym_id",
        "auth_atom_id",
        "pdbx_PDB_model_num",
    ]
    return (
        "data_transport_fixture\n_struct.title 'SIMULATED transport fixture; no predicted coordinates'\nloop_\n"
        + "\n".join("_atom_site." + f for f in fields)
        + "\nATOM 1 N N . THR C 1 1 ? 0 0 0 1 0 1 THR C N 1\n"
        + "ATOM 2 C CA . THR C 1 1 ? 1 0 0 1 0 1 THR C CA 1\n#\n"
    ).encode()


def fixture_worker(folder: Path):
    """Use the worker's real spool and digest validation, substituting only machine execution."""
    req = worker.Request.model_validate_json(sys.stdin.buffer.read())
    cfg = worker.Settings(
        spool=folder / "spool",
        model=MODEL,
        image=folder / "image",
        image_sha256=sha256_bytes(IMAGE),
        weights=folder / "weights",
        weights_sha256=sha256_bytes(WEIGHTS),
    )
    with (folder / "actions.jsonl").open("a") as log:
        log.write(json.dumps(req.action) + "\n")

    if req.action == "start" and not (folder / "dropped-start").exists():
        # The first start request never reaches the worker's durable state machine.
        (folder / "dropped-start").touch()
        raise SystemExit(70)

    def command(args, **kwargs):
        if args[:3] == ["systemctl", "--user", "show-environment"]:
            return ""
        if args[0] == "systemd-run":
            with (folder / "dispatches.jsonl").open("a") as log:
                log.write(json.dumps(req.job_id) + "\n")
            worker.node_run(cfg, req.job_id)
            return ""
        if args[0] == "apptainer" and args[-1] == worker.PROBE_SCRIPT:
            assert "--nv" in args and args[args.index("--network") + 1] == "none"
            return "GPU-1234abcd, Simulated GPU, 0.0"
        if args[0] == "apptainer" and args[-1] == "/usr/local/bin/bq-predict":
            out = cfg.spool / req.job_id / "outputs"
            (out / "prediction.cif").write_bytes(fixture_structure())
            (out / "confidence.json").write_bytes(CONFIDENCE)
            return ""
        raise AssertionError("Unexpected fixture command")

    with (
        patch.object(worker, "command", command),
        patch.object(worker, "missing_prerequisites", return_value=[]),
    ):
        answer = worker.handle(cfg, req)
    if req.action == "start":
        # The scheduler already accepted the work and the worker persisted its terminal receipt.
        # Drop the reply between the worker and the caller.
        raise SystemExit(71)
    print(json.dumps(answer))


async def upload_inputs(controls, sid, folder):
    lines = SOURCE.read_text().splitlines()
    position = next(i for i, line in enumerate(lines) if line.startswith(">1N8Z_3|Chain C|"))
    seq = lines[position + 1]
    result = {}
    for role, name, title in (
        ("sequence", "1n8z-C.fasta", "1N8Z_chain_C"),
        ("msa", "1n8z-C.a3m", "1N8Z_chain_C_query_only_fixture"),
    ):
        data = (">" + title + "\n" + seq + "\n").encode()
        (folder / name).write_bytes(data)

        async def stream(content=data):
            yield content

        row = await artifacts.upload(controls, sid, name, Classification.PUBLIC, stream())
        assert row["hash"] == sha256_bytes(data)
        result[role] = row["hash"]
    return result


def browser_check(controls, sid):
    """Open the collected CIF through the actual packaged workbench and inspect Mol*."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = f"127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(create_app(controls, host, library=False), log_level="error")
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(120):
                if server.started:
                    break
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("The loopback workbench did not start")
            script = """
const {chromium}=require('playwright');
(async()=>{
  const browser=await chromium.launch({channel:process.env.BQ_CHROME_CHANNEL || 'chrome',
    args:['--enable-webgl','--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
  try {
    const page=await browser.newPage();
    await page.goto(process.argv[1]);
    await page.getByRole('heading',{name:'Compute fixture'}).waitFor();
    await page.getByRole('button',{name:'Artifacts',exact:true}).click();
    await page.getByRole('button',{name:'Open prediction.cif',exact:true}).click();
    const viewer=page.getByRole('region',{name:'Result viewer'});
    await viewer.getByLabel('Residue',{exact:true}).selectOption({label:'C · THR 1'});
    if(await viewer.locator('canvas').count()!==1) throw Error('Missing molecular canvas');
    console.log('Mol* opened the simulated C · THR 1 coordinate.');
  } finally {await browser.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
"""
            subprocess.run(
                ["node", "-e", script, "http://" + host + "/?session=" + sid],
                cwd=ROOT / "tests/e2e",
                check=True,
                timeout=60,
            )
        finally:
            server.should_exit = True
            thread.join(10)


def rehearse(folder: Path, *, browser=False) -> dict:
    folder = folder.resolve()
    if any(folder.iterdir()):
        raise ValueError("Choose an empty acceptance directory")
    project = folder / "study"
    worker_dir = folder / "operator"
    worker_dir.mkdir()
    (worker_dir / "image").write_bytes(IMAGE)
    (worker_dir / "weights").write_bytes(WEIGHTS)
    executable = worker_dir / "bioquorum-compute-worker"
    executable.write_text(
        f"#!{sys.executable}\nfrom runpy import run_path\nfrom pathlib import Path\n"
        f"run_path({str(Path(__file__).resolve())!r})['fixture_worker'](Path(__file__).parent)\n"
    )
    executable.chmod(0o700)
    config = worker_dir / "config.toml"
    config.write_text("")
    env = {
        **os.environ,
        "PATH": str(worker_dir) + os.pathsep + os.environ["PATH"],
        "BQ_CONFIG": str(config),
        "COLUMNS": "500",
        "NO_COLOR": "1",
    }

    def cli(*args):
        reply = subprocess.run(
            [sys.executable, "-m", "bioquorum.cli.main", *map(str, args)],
            cwd=folder,
            env=env,
            text=True,
            capture_output=True,
            timeout=65,
        )
        if reply.returncode:
            raise RuntimeError(f"CLI {args[0]} failed: {reply.stderr.strip()}")
        return reply.stdout.strip()

    cli("project", "init", "-C", project, "--classification", "public", "--name", "Compute fixture")
    ws = workspace.load(project, global_config=config)
    controls = ResearchControls(ws)
    sid = controls.new_session("Compute fixture")
    inputs = asyncio.run(upload_inputs(controls, sid, folder))
    config.write_text(
        f'[compute_targets.fixture]\nbackend = "local"\ninstance = "fixture-worker"\n'
        f'local_projects = ["{ws.project_id}"]\n'
    )
    spec = {
        "model": MODEL,
        "weights_sha256": sha256_bytes(WEIGHTS),
        "inputs": inputs,
        "msa_source": "1N8Z-C-query-only-fixture-v1",
        "timeout_s": 40,
    }
    path = folder / "spec.json"
    path.write_text(json.dumps(spec, indent=2) + "\n")
    job = cli("compute", "plan", path, "fixture", "-C", project)

    def act(action):
        return json.loads(cli("compute", "run", action, job, "-C", project))

    missing = act("submit")
    assert missing["state"] == "unknown" and not (worker_dir / "dispatches.jsonl").exists()
    inspected = act("inspect")
    assert inspected["state"] == "unknown" and not (worker_dir / "dispatches.jsonl").exists()
    lost = act("submit")
    assert lost["state"] == "unknown"
    reconciled = act("submit")
    assert reconciled["state"] == "completed"
    first = act("collect")
    second = act("collect")
    assert first == second
    assert json.loads(cli("compute", "show", job, "-C", project)) == first
    for _ in range(2):
        cli("compute", "attach", job, sid, "-C", project)
    cli("db", "rebuild", "--db", ws.state_dir / "bioquorum.db")
    assert json.loads(cli("compute", "show", job, "-C", project)) == first
    trace = [json.loads(line) for line in (worker_dir / "actions.jsonl").read_text().splitlines()]
    dispatches = (worker_dir / "dispatches.jsonl").read_text().splitlines()
    assert trace == [
        "probe",
        "prepare",
        "start",
        "inspect",
        "inspect",
        "start",
        "inspect",
        "collect",
    ]
    assert len(dispatches) == 1
    rows = artifacts.catalog(controls, sid)
    structures = [r for r in rows if r["name"] == "prediction.cif"]
    assert len(structures) == 1 and structures[0]["preview"] == "structure"
    assert (
        artifacts.download(controls, sid, structures[0]["id"])[0].read_bytes()
        == fixture_structure()
    )
    if browser:
        browser_check(controls, sid)
    bundle = Path(cli("export", sid, "-C", project))
    with ZipFile(bundle) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        for name in ("prediction.cif", "confidence.json"):
            (row,) = [v for v in manifest["artifacts"] if v["name"] == name]
            assert sha256_bytes(archive.read(row["path"])) == first["outputs"][name]["content_hash"]
        (attached,) = [
            row["payload"]
            for line in archive.read("conversation.jsonl").splitlines()
            if (row := json.loads(line))["type"] == "compute_job_attached"
        ]
        assert (
            attached["job_id"] == job
            and attached["spec"] == spec
            and attached["outputs"] == first["outputs"]
        )
    return {
        "scope": "Cross-process CLI, JSON stdio and worker spool with a simulated scheduler and predictor",
        "source": "PDB 1N8Z chain C; repository FASTA",
        "source_file_sha256": sha256_file(SOURCE),
        "msa": "One-row query-only alignment for the transfer test",
        "job_id": job,
        "frozen_spec": spec,
        "worker_trace": trace,
        "scheduler_dispatches": len(dispatches),
        "after_lost_start": missing["state"],
        "after_lost_ack": lost["state"],
        "after_reconcile": reconciled["state"],
        "repeated_collect_identical": first == second,
        "store_rebuild_verified": True,
        "viewer_catalog": "structure",
        "molstar_browser": "selected simulated chain C residue THR 1"
        if browser
        else "not exercised",
        "outputs": {k: v["content_hash"] for k, v in first["outputs"].items()},
        "bundle_verified": True,
        "real_gpu_predictions": 0,
        "live_ssh": "not tested",
        "live_slurm": "not tested",
        "live_cloud": "not tested",
        "host_commands_missing": [
            c
            for c in (
                "nvidia-smi",
                "apptainer",
                "systemd-run",
                "srun",
                "sbatch",
                "sacct",
                "scancel",
            )
            if not shutil.which(c)
        ],
        "predictor_image_and_weights": "simulated; no operator-verified model image or weights used",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workdir", type=Path, help="New or empty workspace to keep for inspection"
    )
    parser.add_argument("--report", type=Path)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Verify the viewer with installed Playwright and Chrome",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="bq-compute-trial-") as temporary:
        folder = args.workdir or Path(temporary)
        folder.mkdir(parents=True, exist_ok=True)
        report = rehearse(folder, browser=args.browser)
    text = json.dumps(report, indent=2) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
