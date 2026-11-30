import base64

import pytest

from bioquorum.core.compute import ComputeSpec
from bioquorum.core.hashing import sha256_bytes
from bioquorum.core.ids import new_id
from bioquorum.runtime import compute_worker_service as worker


@pytest.fixture
def case(tmp_path):
    image = tmp_path / "accepted.sif"
    image.write_bytes(b"image")
    weights = tmp_path / "weights"
    weights.write_bytes(b"weights")
    config = worker.Settings(
        spool=tmp_path / "spool",
        model="frozen",
        image=image,
        image_sha256=sha256_bytes(b"image"),
        weights=weights,
        weights_sha256=sha256_bytes(b"weights"),
    )
    data = {"sequence": b"opaque-sequence", "msa": b"opaque-msa"}
    spec = ComputeSpec(
        model="frozen",
        inputs={"sequence": sha256_bytes(data["sequence"]), "msa": sha256_bytes(data["msa"])},
        weights_sha256=config.weights_sha256,
        msa_source="precomputed",
        timeout_s=60,
    )
    payload = {
        "spec": spec.model_dump(),
        "blobs": {sha256_bytes(v): base64.b64encode(v).decode() for v in data.values()},
    }
    return config, worker.Request(
        protocol=1,
        backend="local",
        action="submit",
        job_id=new_id(),
        fingerprint=spec.fingerprint,
        payload=payload,
    )


def test_invalid_blob_precedes_dispatch_and_side_effects(case, monkeypatch):
    config, request = case
    request.payload["blobs"][next(iter(request.payload["blobs"]))] = "AAAA"
    monkeypatch.setattr(worker, "dispatch", lambda *a: pytest.fail("dispatched bad inputs"))
    with pytest.raises(ValueError):
        worker.handle(config, request)
    assert not (config.spool / request.job_id).exists()


def test_lost_response_never_submits_the_same_job_twice(case, monkeypatch):
    config, req = case
    calls = []

    def lost(*args):
        calls.append(1)
        raise OSError("lost ack")

    monkeypatch.setattr(worker, "dispatch", lost)
    monkeypatch.setattr(worker, "observe", lambda *a: ("unknown", None))
    assert worker.handle(config, req)["state"] == "unknown"
    assert worker.handle(config, req)["state"] == "unknown"
    assert len(calls) == 1
    with pytest.raises(ValueError):
        worker.handle(config, req.model_copy(update={"backend": "slurm"}))


def test_scheduler_identity_and_terminal_mapping():
    name = "bq-" + new_id()
    assert worker.slurm_rows("123|" + name + "|PREEMPTED\n", name) == {("123", "preempted")}
    assert worker.slurm_rows("123|other|RUNNING\n123.batch|" + name + "|RUNNING\n", name) == set()
    assert worker.slurm_rows("123|" + name + "|TIMEOUT\n", name) == {("123", "timed_out")}


def test_collects_only_bounded_regular_files_from_verified_manifest(case, tmp_path):
    config, _ = case
    out = tmp_path / "output"
    out.mkdir()
    for name in ("prediction.cif", "confidence.json"):
        (out / name).write_bytes(b"result")
    manifest = worker.outputs(out)
    assert manifest["confidence.json"]["sha256"] == sha256_bytes(b"result")
    (out / "prediction.cif").unlink()
    (out / "prediction.cif").symlink_to(config.weights)
    with pytest.raises((ValueError, OSError)):
        worker.outputs(out)


def test_missing_real_runtime_never_claims_ready(case, monkeypatch):
    config, req = case

    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(worker, "command", missing)
    probe = req.model_copy(update={"action": "probe", "payload": {"spec": req.payload["spec"]}})
    report = worker.handle(config, probe)
    assert not report["ready"] and not report["offline"]
    assert not (config.spool / req.job_id).exists()


def test_slurm_submit_reconcile_collect_and_detect_changed_bytes(case, monkeypatch):
    cfg, base = case
    cfg = cfg.model_copy(update={"partition": "accepted"})
    req = base.model_copy(update={"backend": "slurm"})
    job_name = "bq-" + req.job_id
    root = cfg.spool / req.job_id
    state = "PENDING"
    submitted = []

    def commands(args, **kwargs):
        if args[0] == "sbatch":
            submitted.append(kwargs["stdin"])
            assert ("--job-name=" + job_name.lower()) in args
            assert "--export=NIL" in args and "--gpus=1" in args
            return "12345;cluster"
        if args[0] == "squeue":
            return "" if state == "COMPLETED" else f"12345|{job_name}|{state}"
        if args[0] == "sacct":
            return f"12345|{job_name}|{state}"
        if args[0] == "apptainer":
            assert "--net" in args and args[args.index("--network") + 1] == "none"
            if args[-1] == worker.PROBE_SCRIPT:
                return "GPU-1234abcd, Test GPU, 555.1"
            assert args[-1] == "/usr/local/bin/bq-predict"
            for n in worker.OUTPUTS:
                (root / "outputs" / n).write_bytes(b"synthetic-output")
            return ""
        pytest.fail("Unexpected command")

    monkeypatch.setattr(worker, "command", commands)
    assert worker.handle(cfg, req)["state"] == "queued"
    (root / "scheduler.json").unlink()
    state = "RUNNING"
    assert worker.handle(cfg, req)["remote_id"] == "12345"
    assert len(submitted) == 1
    worker.node_run(cfg, req.job_id)
    state = "COMPLETED"
    action = req.model_copy(update={"action": "collect", "payload": {}})
    final = worker.handle(cfg, action)
    assert final["software"] == cfg.image_sha256 and final["state"] == "completed"
    assert final["outputs"]["prediction.cif"]["sha256"] == sha256_bytes(b"synthetic-output")
    assert worker.handle(cfg, action) == final
    (root / "outputs" / "prediction.cif").write_bytes(b"different")
    with pytest.raises(ValueError):
        worker.handle(cfg, action)


def test_slurm_ambiguous_jobs_do_not_cancel(case, monkeypatch):
    cfg, req = case
    cfg = cfg.model_copy(update={"partition": "accepted"})
    req = req.model_copy(update={"backend": "slurm"})
    name = "bq-" + req.job_id

    def commands(args, **kwargs):
        if args[0] == "sbatch":
            return "123"
        if args[0] == "squeue":
            return f"123|{name}|RUNNING\n124|{name}|PENDING"
        pytest.fail("An ambiguous job was cancelled")

    monkeypatch.setattr(worker, "command", commands)
    assert worker.handle(cfg, req)["state"] == "unknown"
    assert (
        worker.handle(cfg, req.model_copy(update={"action": "cancel", "payload": {}}))["state"]
        == "unknown"
    )


def test_systemd_cancel_waits_for_stop_and_recognizes_unloaded_unit(case, monkeypatch):
    cfg, req = case
    stopped = False

    def commands(args, **kwargs):
        nonlocal stopped
        if args[0] == "systemd-run":
            assert "--property=KillMode=control-group" in args
            return ""
        if "show" in args:
            if stopped:
                return "LoadState=not-found\nActiveState=inactive\nSubState=dead\nResult=success"
            return "LoadState=loaded\nActiveState=active\nSubState=running\nResult=success"
        if "stop" in args:
            stopped = True
            return ""
        pytest.fail("Unexpected command")

    monkeypatch.setattr(worker, "command", commands)
    assert worker.handle(cfg, req)["state"] == "running"
    cancel = req.model_copy(update={"action": "cancel", "payload": {}})
    assert worker.handle(cfg, cancel)["state"] == "cancelled"
    assert worker.handle(cfg, cancel)["state"] == "cancelled"


def test_delayed_shared_manifest_keeps_collection_recoverable(case, monkeypatch):
    cfg, req = case
    req = req.model_copy(update={"backend": "slurm"})
    monkeypatch.setattr(worker, "dispatch", lambda *args: None)
    monkeypatch.setattr(worker, "observe", lambda *args: ("completed", "123"))
    assert worker.handle(cfg, req)["state"] == "unknown"
    out = cfg.spool / req.job_id / "outputs"
    for name in worker.OUTPUTS:
        (out / name).write_bytes(b"example")
    worker.atomic(
        out.parent / "output.json",
        {
            "hardware": "one-gpu",
            "software": cfg.image_sha256,
            "hashes": {k: sha256_bytes(b"example") for k in worker.OUTPUTS},
        },
    )
    assert (
        worker.handle(cfg, req.model_copy(update={"action": "collect", "payload": {}}))["state"]
        == "completed"
    )


def test_probe_missing_setup_returns_structured_reply_without_identifiers(
    case, monkeypatch, capsys
):
    import io
    import sys
    from types import SimpleNamespace

    _, req = case
    probe = req.model_copy(update={"action": "probe", "payload": {"spec": req.payload["spec"]}})
    monkeypatch.setattr(
        sys, "stdin", SimpleNamespace(buffer=io.BytesIO(probe.model_dump_json().encode()))
    )
    monkeypatch.setattr(sys, "argv", ["bioquorum-compute-worker"])

    def missing():
        raise FileNotFoundError("private admin path")

    monkeypatch.setattr(worker, "settings", missing)
    assert worker.main() == 0
    reply = capsys.readouterr().out
    assert '"worker_configuration"' in reply and "private admin path" not in reply


def test_oversize_output_has_digest_and_onsite_condition_without_inline_bytes(tmp_path):
    body = b"data" * (worker.MAX_FILE // 4 + 1)
    (tmp_path / "prediction.cif").write_bytes(body)
    (tmp_path / "confidence.json").write_bytes(b"{}")
    rows = worker.outputs(tmp_path)
    assert rows["prediction.cif"] == {
        "sha256": sha256_bytes(body),
        "size": len(body),
        "retrieval": "authorized_worker_spool",
    }
    assert rows["confidence.json"]["content"] == base64.b64encode(b"{}").decode()


def test_slurm_accounting_recovers_normalized_legacy_job_names():
    name = "bq-" + new_id()
    assert worker.slurm_rows(f"327|{name.lower()}|COMPLETED", name) == {("327", "completed")}
