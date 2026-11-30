import base64

import pytest

from bioquorum.application import compute_jobs as jobs
from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.compute import ComputeSpec, ComputeTarget
from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_bytes
from bioquorum.storage.rebuild import rebuild


class Endpoint:
    def __init__(self):
        self.remote = "124"
        self.submissions = 0
        self.corrupt = False
        self.state = "completed"

    async def request(self, action, job_id, fingerprint, payload) -> dict:
        if action == "probe":
            return dict(job_id=job_id, fingerprint=fingerprint, ready=True, offline=True)
        if action == "submit":
            self.submissions += 1
            raise TimeoutError
        outputs = {}
        if action == "collect":
            for name in ("prediction.cif", "confidence.json"):
                body = name.encode()
                outputs[name] = {
                    "sha256": "0" * 64 if self.corrupt else sha256_bytes(body),
                    "content": base64.b64encode(body).decode(),
                }
        return dict(
            job_id=job_id,
            fingerprint=fingerprint,
            remote_id=self.remote,
            state=self.state,
            outputs=outputs,
            hardware="gpu-fixture",
            software="engine-fixture",
            billed_microusd=None,
        )


@pytest.fixture
async def project(tmp_path):
    ws = workspace.init_project(tmp_path, name="compute", classification=Classification.PUBLIC)
    controls = ResearchControls(ws)
    from bioquorum.application.artifacts import upload

    sid = controls.new_session("Prediction materials")
    inputs = {}

    async def content(name):
        yield name.encode()

    for name in ("sequence", "msa"):
        row = await upload(controls, sid, name + ".fa", Classification.PUBLIC, content(name))
        inputs[name] = row["hash"]
    spec = ComputeSpec.model_validate(
        dict(
            inputs=inputs,
            model="fixture-v1",
            weights_sha256="2" * 64,
            msa_source="fixture-alignment-v1",
            timeout_s=30,
        )
    )
    return controls, spec


def target(**changes):
    return ComputeTarget.model_validate(dict(alias="test", backend="local", **changes))


@pytest.mark.anyio
async def test_lost_receipt_restart_corrupt_result_and_idempotent_recovery(project):
    controls, spec = project
    endpoint = Endpoint()
    dest = target()
    job = await jobs.plan(controls, spec, dest)
    await jobs.operate(controls, job, dest, endpoint, "submit")
    controls = ResearchControls(controls.ws)
    await jobs.operate(controls, job, dest, endpoint, "submit")
    assert endpoint.submissions == 1
    endpoint.corrupt = True
    with pytest.raises(ValueError):
        await jobs.operate(controls, job, dest, endpoint, "collect")
    assert not jobs.show(controls, job)["outputs"]
    endpoint.corrupt = False
    await jobs.operate(controls, job, dest, endpoint, "collect")
    saved = jobs.show(controls, job)
    assert set(saved["outputs"]) == {"prediction.cif", "confidence.json"}
    await jobs.operate(controls, job, dest, endpoint, "collect")
    rebuild(controls.store.db)
    assert jobs.show(controls, job) == saved
    assert endpoint.submissions == 1


@pytest.mark.anyio
async def test_target_identity_change_refused_and_cancel_uncertain(project):
    controls, spec = project
    job = await jobs.plan(controls, spec, target())
    with pytest.raises(ValueError):
        await jobs.operate(controls, job, target(instance="changed"), Endpoint(), "submit")
    endpoint = Endpoint()
    await jobs.operate(controls, job, target(), endpoint, "submit")
    endpoint.state = "unknown"
    await jobs.operate(controls, job, target(), endpoint, "cancel")
    assert jobs.show(controls, job)["state"] == "unknown"


@pytest.mark.anyio
async def test_viewer_attachment_and_session_bundle(project):
    from zipfile import ZipFile

    from bioquorum.application import artifacts, verify

    controls, spec = project
    sid = controls.new_session("Prediction")
    job_id = await jobs.plan(controls, spec, target())
    endpoint = Endpoint()
    await jobs.operate(controls, job_id, target(), endpoint, "submit")
    await jobs.operate(controls, job_id, target(), endpoint, "collect")
    await jobs.attach(controls, job_id, sid)
    await jobs.attach(controls, job_id, sid)
    rows = artifacts.catalog(controls, sid)
    assert len(rows) == 2
    assert {row["preview"] for row in rows} == {"structure", None}
    bundle = await verify.export_bundle(controls, sid)
    with ZipFile(verify.bundle_file(controls, sid, bundle["id"])) as archive:
        assert any(
            b"compute_job_attached" in archive.read(p)
            for p in archive.namelist()
            if p.endswith(".jsonl")
        )


@pytest.mark.anyio
async def test_cloud_unknown_cost_holds_reservation_until_actual_bill(project):
    from asyncio import gather

    controls, spec = project
    dest = ComputeTarget(
        alias="metered",
        backend="cloud",
        rate_microusd_s=2,
        enforced_timeout_s=30,
        budget_microusd=70,
        concurrency=2,
    )
    first, second = await jobs.plan(controls, spec, dest), await jobs.plan(controls, spec, dest)
    endpoint = Endpoint()
    outcome = await gather(
        *(jobs.operate(controls, j, dest, endpoint, "submit") for j in (first, second)),
        return_exceptions=True,
    )
    assert sum(isinstance(v, ValueError) for v in outcome) == 1
    assert endpoint.submissions == 1
    used, other = (first, second) if not isinstance(outcome[0], Exception) else (second, first)
    await jobs.operate(controls, used, dest, endpoint, "inspect")
    with pytest.raises(ValueError, match="cost"):
        await jobs.operate(controls, other, dest, endpoint, "submit")

    class Billed(Endpoint):
        async def request(self, action, job_id, fingerprint, payload) -> dict:
            data = await super().request(action, job_id, fingerprint, payload)
            return {**data, "billed_microusd": 10}

    await jobs.operate(controls, used, dest, Billed(), "inspect")
    await jobs.operate(controls, other, dest, endpoint, "submit")
    assert endpoint.submissions == 2


@pytest.mark.anyio
async def test_compare_two_independent_jobs_and_unknown_fingerprints(project):
    controls, spec = project
    dest = target()
    first, second = await jobs.plan(controls, spec, dest), await jobs.plan(controls, spec, dest)
    assert jobs.compare(controls, first, second)["environment_match"] is None
    for job_id in (first, second):
        endpoint = Endpoint()
        endpoint.remote = job_id
        await jobs.operate(controls, job_id, dest, endpoint, "submit")
        await jobs.operate(controls, job_id, dest, endpoint, "collect")
    report = jobs.compare(controls, first, second)
    assert report["environment_match"] and report["outputs_match"]
    assert report["numerical_tolerance"] == "not_assessed"
    with pytest.raises(ValueError):
        jobs.compare(controls, first, first)


@pytest.mark.anyio
async def test_public_provenance_required_before_dispatch(project):
    controls, spec = project
    raw = controls.ws.cas().put_bytes(b"unclassified bytes")
    with pytest.raises(ValueError, match="public upload"):
        await jobs.plan(
            controls,
            spec.model_copy(update={"inputs": dict(spec.inputs, msa=raw.content_hash)}),
            target(),
        )


@pytest.mark.anyio
async def test_concurrent_dispatch_across_two_application_instances(project):
    import asyncio
    import threading

    controls, spec = project
    dest = target()
    job = await jobs.plan(controls, spec, dest)
    both_probed = threading.Barrier(2)

    class SlowProbe(Endpoint):
        async def request(self, action, job_id, fingerprint, payload) -> dict:
            if action == "probe":
                await asyncio.to_thread(both_probed.wait, 10)
            return await super().request(action, job_id, fingerprint, payload)

    endpoint = SlowProbe()

    def dispatch():
        return asyncio.run(
            jobs.operate(ResearchControls(controls.ws), job, dest, endpoint, "submit")
        )

    replies = await asyncio.gather(
        asyncio.to_thread(dispatch), asyncio.to_thread(dispatch), return_exceptions=True
    )
    assert endpoint.submissions == 1
    assert any(isinstance(value, ValueError) for value in replies)
    assert jobs.show(controls, job)["state"] == "unknown"


@pytest.mark.anyio
async def test_probe_rejection_preserves_plan_and_names_missing_prerequisites(project):
    controls, spec = project
    job = await jobs.plan(controls, spec, target())

    class Missing(Endpoint):
        async def request(self, action, job_id, fingerprint, payload) -> dict:
            assert action == "probe" and "blobs" not in payload
            return dict(
                job_id=job_id,
                fingerprint=fingerprint,
                ready=False,
                offline=False,
                missing=["weights_file", "site specific details"],
            )

    with pytest.raises(ValueError, match="weights_file") as exc:
        await jobs.operate(controls, job, target(), Missing(), "submit")
    assert "site specific" not in str(exc.value)
    assert jobs.show(controls, job)["state"] == "planned"
