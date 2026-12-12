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
        self.remote: str | None = "124"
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


@pytest.mark.anyio
@pytest.mark.parametrize(
    "interrupted", ["before_prepare", "after_prepare", "before_start", "after_start"]
)
async def test_retry_uses_confirmed_worker_preparation_after_restart(project, interrupted):
    controls, spec = project
    dest = target()
    job = await jobs.plan(controls, spec, dest)

    class PreparingWorker:
        def __init__(self):
            self.prepared = False
            self.runs = 0
            self.once = True

        async def request(self, action, job_id, fingerprint, payload):
            identity = dict(job_id=job_id, fingerprint=fingerprint)
            if self.once and interrupted == "before_" + action:
                self.once = False
                raise TimeoutError
            if action == "probe":
                return dict(**identity, ready=True, offline=True, prepare_before_dispatch=True)
            if action == "prepare":
                assert set(payload["blobs"]) == set(spec.inputs.values())
                self.prepared = True
            elif action == "start":
                assert self.prepared and not self.runs and not payload
                self.runs += 1
            else:
                assert action == "inspect" and not payload
            if self.once and interrupted == "after_" + action:
                self.once = False
                raise TimeoutError
            if self.runs:
                return dict(**identity, state="running", remote_id="321")
            return dict(**identity, state="unknown", preparation="ready")

    endpoint = PreparingWorker()
    try:
        await jobs.operate(controls, job, dest, endpoint, "submit")
    except ValueError:
        assert interrupted.endswith("prepare")
    if interrupted.endswith("prepare"):
        assert jobs.show(controls, job)["state"] == "planned"
    controls = ResearchControls(controls.ws)
    await jobs.operate(controls, job, dest, endpoint, "submit")
    await jobs.operate(controls, job, dest, endpoint, "submit")
    assert endpoint.runs == 1
    assert jobs.show(controls, job)["remote_id"] == "321"


@pytest.mark.anyio
async def test_legacy_dispatch_releases_slot_only_after_worker_operator_attestation(project):
    controls, spec = project
    dest = target()
    job = await jobs.plan(controls, spec, dest)
    other = await jobs.plan(controls, spec, dest)
    old = Endpoint()
    await jobs.operate(controls, job, dest, old, "submit")
    old.state = "unknown"
    old.remote = None
    await jobs.operate(controls, job, dest, old, "submit")
    with pytest.raises(ValueError, match="concurrency"):
        await jobs.operate(controls, other, dest, old, "submit")
    assert old.submissions == 1

    class Upgraded:
        async def request(self, action, job_id, fingerprint, payload):
            assert action == "inspect" and not payload
            return dict(
                job_id=job_id,
                fingerprint=fingerprint,
                state="cancelled",
                preparation="retired_by_operator",
            )

    saved = await jobs.operate(controls, job, dest, Upgraded(), "submit")
    assert saved["state"] == "cancelled" and saved["remote_id"] is None
    assert saved["cancellation_basis"] == "worker_operator_attestation"
    rebuild(controls.store.db)
    assert jobs.show(controls, job) == saved
    await jobs.operate(controls, other, dest, old, "submit")
    assert old.submissions == 2


@pytest.mark.anyio
@pytest.mark.parametrize("change_after", ["probe", "prepare"])
async def test_reclassification_between_worker_steps_stops_outbound_requests(project, change_after):
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor

    controls, spec = project
    job = await jobs.plan(controls, spec, target())
    actions = []

    class ChangingSite:
        async def request(self, action, job_id, fingerprint, payload):
            actions.append(action)
            if action == change_after:
                controls.store.append(
                    ev.ProjectSettingsChanged(
                        project_id=controls.ws.project_id,
                        prior_revision=None,
                        patch={"project": {"classification": "internal"}},
                    ),
                    actor=Actor.USER,
                    session_id=None,
                )
            identity = dict(job_id=job_id, fingerprint=fingerprint)
            if action == "probe":
                return dict(**identity, ready=True, offline=True, prepare_before_dispatch=True)
            assert action == "prepare"
            return dict(**identity, state="unknown", preparation="ready")

    with pytest.raises(ValueError):
        await jobs.operate(controls, job, target(), ChangingSite(), "submit")
    assert actions == (["probe"] if change_after == "probe" else ["probe", "prepare"])
    assert jobs.show(controls, job)["state"] == "planned"


def test_legacy_compute_event_upgrade_cannot_assign_a_cancellation_basis():
    from bioquorum.core import events as ev

    assert ev.latest_version("compute_job_updated") == 2
    old = ev.payload_class("compute_job_updated", 1).model_validate(
        dict(project_id="project", job_id="job", prior_revision="plan", state="unknown")
    )
    old_fields = old.model_dump()
    upgraded = ev.upgrade_payload("compute_job_updated", 1, old_fields)
    assert "cancellation_basis" not in old_fields
    assert ev.ComputeJobUpdated.model_validate(upgraded).cancellation_basis is None


@pytest.mark.anyio
async def test_older_typed_compute_payload_checks_project_reservation_before_append(project):
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor

    controls, _ = project
    old = ev.payload_class("compute_job_updated", 1).model_validate(
        dict(
            project_id=controls.ws.project_id,
            job_id="missing",
            prior_revision="missing",
            state="running",
        )
    )
    with pytest.raises(ValueError, match="Job changed"):
        controls.store.append(old, actor=Actor.USER, session_id=None)


@pytest.mark.anyio
async def test_cancel_after_unconfirmed_preparation_never_starts_job(project):
    controls, spec = project
    dest = target()
    job = await jobs.plan(controls, spec, dest)
    actions = []

    class Prepared:
        cancelled = False

        async def request(self, action, job_id, fingerprint, payload):
            actions.append(action)
            identity = dict(job_id=job_id, fingerprint=fingerprint)
            if action == "probe":
                return {**identity, "ready": True, "offline": True, "prepare_before_dispatch": True}
            if action == "prepare":
                raise TimeoutError("lost prepare receipt")
            if action == "cancel":
                self.cancelled = True
            elif action != "inspect":
                pytest.fail("A cancellation dispatched the job")
            if self.cancelled:
                return {**identity, "state": "cancelled", "preparation": "cancelled"}
            return {**identity, "state": "unknown", "preparation": "ready"}

    worker = Prepared()
    with pytest.raises(ValueError, match="preparation unconfirmed"):
        await jobs.operate(controls, job, dest, worker, "submit")
    assert jobs.show(controls, job)["state"] == "planned"
    controls = ResearchControls(controls.ws)
    result = await jobs.operate(controls, job, dest, worker, "cancel")
    assert actions == ["probe", "prepare", "inspect", "cancel"]
    assert (
        result["state"] == "cancelled" and result["cancellation_basis"] == "worker_before_dispatch"
    )
    assert not result["remote_id"] and not result["reserved_microusd"]


@pytest.mark.anyio
async def test_unknown_planned_worker_does_not_receive_cancel_or_claim_cancellation(project):
    controls, spec = project
    dest = target()
    job = await jobs.plan(controls, spec, dest)

    class Legacy:
        async def request(self, action, job_id, fingerprint, payload):
            assert action == "inspect"
            return dict(job_id=job_id, fingerprint=fingerprint, state="unknown")

    with pytest.raises(ValueError, match="confirm"):
        await jobs.operate(controls, job, dest, Legacy(), "cancel")
    assert jobs.show(controls, job)["state"] == "planned"


@pytest.mark.anyio
async def test_collected_environment_is_not_rewritten_by_later_inspection(project):
    controls, spec = project
    endpoint = Endpoint()
    dest = target()
    job = await jobs.plan(controls, spec, dest)
    await jobs.operate(controls, job, dest, endpoint, "submit")
    saved = await jobs.operate(controls, job, dest, endpoint, "collect")

    class Changed(Endpoint):
        async def request(self, action, job_id, fingerprint, payload):
            reply = await super().request(action, job_id, fingerprint, payload)
            return {**reply, "hardware": "different-gpu"}

    with pytest.raises(ValueError, match="environment"):
        await jobs.operate(controls, job, dest, Changed(), "inspect")
    assert jobs.show(controls, job) == saved


@pytest.mark.anyio
@pytest.mark.parametrize(
    "unsafe",
    [{"state": "planned"}, {"state": "cancelled"}, {"state": "unknown", "billed_microusd": 0}],
)
async def test_an_unconfirmed_job_keeps_its_reservation_against_invalid_updates(project, unsafe):
    from bioquorum.core import events as ev
    from bioquorum.core.enums import Actor

    controls, spec = project
    dest = ComputeTarget(
        alias="test", backend="cloud", rate_microusd_s=1, budget_microusd=100, enforced_timeout_s=60
    )
    job = await jobs.plan(controls, spec, dest)
    saved = await jobs.operate(controls, job, dest, Endpoint(), "submit")
    assert saved["state"] == "unknown" and saved["reserved_microusd"] == spec.timeout_s
    event = ev.ComputeJobUpdated.model_validate(
        {
            "project_id": controls.ws.project_id,
            "job_id": job,
            "prior_revision": saved["revision"],
            **unsafe,
        }
    )
    with pytest.raises(ValueError):
        controls.store.append(event, actor=Actor.USER, session_id=None)
    assert jobs.show(controls, job) == saved


@pytest.mark.anyio
async def test_compute_writers_respect_sdk_ownership_until_release(project, monkeypatch):
    import asyncio

    from typer.testing import CliRunner

    from bioquorum.cli import compute
    from bioquorum.cli.main import app
    from bioquorum.sdk import open_project

    controls, spec = project
    root = controls.ws.root
    spec_file = root / "request.json"
    spec_file.write_text(spec.model_dump_json())
    sid = controls.new_session("Collect here")
    dest, endpoint = target(), Endpoint()
    ready = await jobs.plan(controls, spec, dest)
    await jobs.operate(controls, ready, dest, endpoint, "submit")
    await jobs.operate(controls, ready, dest, endpoint, "collect")
    waiting = await jobs.plan(controls, spec, dest)
    monkeypatch.setattr(jobs, "configured", lambda *_: dest)
    monkeypatch.setattr(compute, "WorkerProcess", lambda _: endpoint)
    commands = (
        ["plan", str(spec_file), dest.alias],
        ["run", "submit", waiting],
        ["attach", ready, sid],
    )

    async def run(args):
        return await asyncio.to_thread(CliRunner().invoke, app, ["compute", *args, "-C", str(root)])

    async with open_project(root):
        prior = controls.store.count()
        for command in commands:
            result = await run(command)
            assert result.exit_code == 1 and "owns this project" in result.output
            assert controls.store.count() == prior
            assert endpoint.submissions == 1
        assert (await run(["list"])).exit_code == 0
    for command in commands:
        result = await run(command)
        assert result.exit_code == 0, result.output
    assert endpoint.submissions == 2
    assert controls.store.read(sid, types=["compute_job_attached"])


@pytest.mark.anyio
async def test_visible_permission_edit_does_not_authorize_remote_submit_on_reopen(project):
    from bioquorum.application.settings import SettingsEdit, save

    controls, spec = project
    root = controls.ws.root
    (root / "bioquorum.toml").write_text('[permissions]\nrevoked=[["network","*"]]\n')
    owner = ResearchControls(workspace.load(root))
    dest = ComputeTarget(alias="worker", backend="ssh")
    job = await jobs.plan(owner, spec, dest)
    endpoint = Endpoint()
    with pytest.raises(ValueError, match=r"(?i)denied|revoked"):
        await jobs.operate(owner, job, dest, endpoint, "submit")
    save(
        owner,
        SettingsEdit(revision=None, patch={"permissions": {"revoked": [["execute", "python"]]}}),
    )
    reopened = ResearchControls(workspace.load(root))
    with pytest.raises(ValueError, match=r"(?i)denied|revoked"):
        await jobs.operate(reopened, job, dest, endpoint, "submit")
    assert endpoint.submissions == 0
