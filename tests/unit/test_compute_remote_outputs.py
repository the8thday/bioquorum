import pytest

from bioquorum.application import compute_jobs as jobs
from bioquorum.core.hashing import sha256_bytes
from bioquorum.storage.rebuild import rebuild
from tests.unit.test_compute_jobs import Endpoint, project, target  # noqa: F401


@pytest.mark.anyio
@pytest.mark.parametrize("only_remote", [False, True])
async def test_remote_output_receipt_is_replayable_but_not_locally_viewable(project, only_remote):  # noqa: F811
    controls, spec = project
    sid = controls.new_session("Structure outputs")
    job_id = await jobs.plan(controls, spec, target())

    class WithReference(Endpoint):
        collections = 0

        async def request(self, action, job_id, fingerprint, payload):
            result: dict = dict(await super().request(action, job_id, fingerprint, payload))
            if action == "collect":
                self.collections += 1
                for name in (
                    ["prediction.cif", "confidence.json"] if only_remote else ["prediction.cif"]
                ):
                    result["outputs"][name] = {
                        "size": 6_000_000,
                        "sha256": sha256_bytes(name.encode()),
                        "retrieval": "authorized_worker_spool",
                    }
            return result

    endpoint = WithReference()
    await jobs.operate(controls, job_id, target(), endpoint, "submit")
    saved = await jobs.operate(controls, job_id, target(), endpoint, "collect")
    assert set(saved["outputs"]) == (set() if only_remote else {"confidence.json"})
    assert saved["remote_outputs"]["prediction.cif"]["size"] == 6_000_000
    with pytest.raises(ValueError, match="worker"):
        jobs.output(controls, job_id, "prediction.cif")
    with pytest.raises(ValueError, match="verified outputs"):
        await jobs.attach(controls, job_id, sid)
    await jobs.operate(controls, job_id, target(), endpoint, "collect")
    rebuild(controls.store.db)
    assert jobs.show(controls, job_id) == saved and endpoint.collections == 1
