"""Plan, submit once, reconcile and collect external compute jobs via audited tools."""

import base64
import tomllib

from pydantic import BaseModel, ValidationError

from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.application.settings import project_state
from bioquorum.core import events as ev
from bioquorum.core.compute import (
    MAX_INLINE_BYTES,
    OUTPUTS,
    TERMINAL,
    Action,
    ComputeSpec,
    ComputeTarget,
    RemoteOutput,
    WorkerReply,
)
from bioquorum.core.enums import Actor, Classification, DataKind, PermissionClass, PermissionScope
from bioquorum.core.hashing import sha256_bytes
from bioquorum.core.ids import new_id
from bioquorum.core.refs import DataRef
from bioquorum.policy.permissions import PermissionRequest
from bioquorum.policy.secrets import require_recordable
from bioquorum.runtime.compute_worker import Endpoint, WorkerProcess
from bioquorum.storage.compute_jobs import TYPES, records
from bioquorum.tools import ToolContext, ToolResult, ToolSpec, invoke


def configured(ws: workspace.Workspace, alias: str) -> ComputeTarget:
    path = ws.user_config_path or workspace.global_config_path()
    try:
        if path.absolute().is_relative_to(ws.root) or path.resolve().is_relative_to(ws.root):
            raise ValueError
        entry = tomllib.loads(path.read_text())["compute_targets"][alias]
        projects = entry.pop("local_projects")
        if not isinstance(projects, list) or ws.project_id not in projects:
            raise ValueError
        target = ComputeTarget(alias=alias, **entry)
        require_recordable(target.instance)
        return target
    except (KeyError, TypeError, ValueError, OSError):
        raise ValueError("No valid user-owned compute target for this project and alias") from None


def all_jobs(controls: ResearchControls) -> dict[str, dict]:
    events = controls.store.read(None, types=list(TYPES))
    return records(
        (e.id, e.type, e.payload)
        for e in events
        if e.payload["project_id"] == controls.ws.project_id
    )


def show(controls: ResearchControls, job_id: str) -> dict:
    if job := all_jobs(controls).get(job_id):
        return job
    raise ValueError("Job is unavailable in this project")


class _Job(BaseModel):
    job_id: str


async def plan(controls: ResearchControls, spec: ComputeSpec, target: ComputeTarget) -> str:
    async def record(args: _Job, ctx: ToolContext[None]) -> ToolResult:
        for name in (spec.model, spec.msa_source, target.alias, target.instance):
            require_recordable(name)
        for digest in spec.inputs.values():
            if ctx.require_cas().verified_path(digest).stat().st_size > 4 * 1024 * 1024:
                raise ValueError("Input exceeds the worker transfer limit")
        ctx.store.append(
            ev.ComputeJobPlanned(
                project_id=controls.ws.project_id, job_id=args.job_id, spec=spec, target=target
            ),
            actor=Actor.USER,
            session_id=None,
            causation_id=ctx.requested_event_id,
        )
        return ToolResult.text(args.job_id)

    return await invoke_project(
        controls,
        ToolSpec(
            "plan_compute_job",
            "Freeze a structure job",
            record,
            PermissionClass.WRITE_FS,
            args_model=_Job,
        ),
        {"job_id": new_id()},
    )


async def operate(
    controls: ResearchControls,
    job_id: str,
    target: ComputeTarget,
    endpoint: Endpoint,
    action: Action,
) -> dict:
    ws = controls.ws
    if controls.demo:
        raise ValueError("Compute commands require a researcher project")
    permission = PermissionClass.EXECUTE if target.backend == "local" else PermissionClass.NETWORK
    destination = "compute:" + target.alias

    def permissions():
        project_state(controls)
        policy = workspace.default_permissions(ws, allow=[], servers=[])
        policy.grant(permission, destination, PermissionScope.PROJECT, project_id=ws.project_id)
        return policy

    def check_target():
        if isinstance(endpoint, WorkerProcess) and configured(ws, target.alias) != target:
            raise ValueError("Compute authorization changed")
        if (
            permissions().lookup(
                PermissionRequest(permission, destination, project_id=ws.project_id)
            )
            is None
        ):
            raise ValueError("Compute permission was revoked")
        if (
            controls.store.effective_classification(ws.classification, None, ws.project_id)
            != Classification.PUBLIC
        ):
            raise ValueError("This compute protocol currently accepts public inputs only")

    async def run(args: _Job, ctx: ToolContext[None]) -> ToolResult:
        job = show(controls, args.job_id)
        spec = ComputeSpec.model_validate(job["spec"])
        if ComputeTarget.model_validate(job["target"]).identity != target.identity:
            raise ValueError("Configured target changed since planning")
        check_target()
        if action == "collect" and (job["outputs"] or job["remote_outputs"]):
            return ToolResult.text(job_id)
        cancel_staged = (
            action == "cancel" and job["state"] == "planned" and target.backend != "cloud"
        )
        if action != "submit" and job["state"] == "planned" and not cancel_staged:
            raise ValueError("Job has not been submitted")
        method: str = action
        payload: dict = {}

        def append(state, **updates):
            event = ev.ComputeJobUpdated(
                project_id=ws.project_id,
                job_id=job_id,
                prior_revision=job["revision"],
                state=state,
                **{
                    **{
                        k: job[k]
                        for k in (
                            "remote_id",
                            "cancellation_basis",
                            "hardware",
                            "software",
                            "outputs",
                            "remote_outputs",
                            "billed_microusd",
                        )
                    },
                    **updates,
                },
            )
            saved = ctx.store.append(
                event, actor=Actor.USER, session_id=None, causation_id=ctx.requested_event_id
            )
            job.update(saved.payload, revision=saved.id)

        async def request(operation: str, body: dict) -> WorkerReply:
            check_target()
            result = await endpoint.request(operation, job_id, spec.fingerprint, body)
            reply = WorkerReply.model_validate(result)
            if reply.job_id != job_id or reply.fingerprint != spec.fingerprint:
                raise ValueError("Worker reply does not identify the frozen job")
            return reply

        if action == "submit" and job["state"] == "planned":
            if target != ComputeTarget.model_validate(job["target"]):
                raise ValueError("Resource limits changed; plan a new job")
            probe = await endpoint.request(
                "probe", job_id, spec.fingerprint, {"spec": spec.model_dump()}
            )
            if (
                probe.get("job_id") != job_id
                or probe.get("fingerprint") != spec.fingerprint
                or probe.get("ready") is not True
                or probe.get("offline") is not True
            ):
                allowed = {
                    "worker_configuration",
                    "weights_file",
                    "image_file",
                    "slurm_partition",
                    "srun",
                    "sbatch",
                    "scancel",
                    "squeue",
                    "sacct",
                    "apptainer",
                    "systemctl",
                    "systemd-run",
                    "model_gpu_or_isolation_probe",
                }
                missing = probe.get("missing", [])
                reasons = (
                    [s for s in missing if isinstance(s, str) and s in allowed]
                    if isinstance(missing, list)
                    else []
                )
                raise ValueError(
                    "Worker prerequisites unconfirmed: "
                    + (", ".join(reasons) or "GPU, model or isolation")
                )
            check_target()
            payload = {"spec": spec.model_dump(), "blobs": {}}
            for digest in set(spec.inputs.values()):
                path = ctx.require_cas().verified_path(digest)
                if path.stat().st_size > 4 * 1024 * 1024:
                    raise ValueError("Input exceeds the worker transfer limit")
                payload["blobs"][digest] = base64.b64encode(path.read_bytes()).decode("ascii")
            if probe.get("prepare_before_dispatch") is True and target.backend != "cloud":
                try:
                    preparation = await request("prepare", payload)
                except (OSError, ValidationError):
                    raise ValueError("Worker preparation unconfirmed; retry the same job") from None
                if preparation.preparation != "ready":
                    raise ValueError("Worker did not confirm an unlaunched, prepared job")
                method = "start"
                payload = {}
            check_target()
            append("dispatching")
        elif action == "submit":
            method = "inspect"

        try:
            if cancel_staged:
                reply = await request("inspect", {})
                if reply.preparation in ("staging", "ready"):
                    reply = await request("cancel", {})
                if reply.preparation not in ("cancelled", "retired_by_operator"):
                    raise ValueError("Worker could not confirm a cancellation before dispatch")
            else:
                reply = await request(method, payload)
            if (
                action == "submit"
                and method == "inspect"
                and reply.preparation == "ready"
                and target.backend != "cloud"
                and job["state"] in ("dispatching", "unknown")
                and job["remote_id"] is None
            ):
                if target != ComputeTarget.model_validate(job["target"]):
                    raise ValueError("Resource limits changed before starting the prepared job")
                reply = await request("start", {})
        except (OSError, ValidationError):
            if cancel_staged:
                raise ValueError(
                    "Worker could not confirm a cancellation before dispatch"
                ) from None
            if job["state"] not in TERMINAL and job["state"] != "unknown":
                append("unknown")
            return ToolResult.text(
                "Worker state unknown; reconcile the recorded submission identity"
            )
        if reply.preparation and (target.backend == "cloud" or job["remote_id"] is not None):
            raise ValueError("Preparation receipt conflicts with the recorded job")
        undispatched = {
            "cancelled": "worker_before_dispatch",
            "retired_by_operator": "worker_operator_attestation",
        }.get(reply.preparation or "")
        if reply.state != "unknown" and not reply.remote_id and not undispatched:
            raise ValueError("Worker response lacks a remote job identity")
        for label in (reply.remote_id, reply.hardware, reply.software):
            if label:
                require_recordable(label)
        if reply.remote_id and job["remote_id"] and reply.remote_id != job["remote_id"]:
            raise ValueError("Remote job identity changed")
        outputs = job["outputs"]
        remote_outputs = job["remote_outputs"]
        if method == "collect" and reply.state == "completed":
            if set(reply.outputs) != OUTPUTS or not reply.hardware or not reply.software:
                raise ValueError("Complete output and environment manifest required")
            checked = {}
            remote_outputs = {}
            for name, blob in reply.outputs.items():
                if isinstance(blob, RemoteOutput):
                    remote_outputs[name] = blob.model_dump(mode="json")
                    continue
                data = base64.b64decode(blob.content, validate=True)
                if (
                    not 0 < len(data) <= MAX_INLINE_BYTES
                    or sha256_bytes(data) != blob.sha256
                    or (blob.size is not None and blob.size != len(data))
                ):
                    raise ValueError("Output content does not match the manifest")
                checked[name] = data
            outputs = {
                k: ctx.require_cas().put_bytes(v, kind=DataKind.FILE).model_dump(mode="json")
                for k, v in checked.items()
            }
        elif reply.outputs:
            raise ValueError("Unexpected result payload outside collection")
        if reply.billed_microusd is not None and reply.state not in TERMINAL:
            raise ValueError("A final bill requires a terminal state")
        changes = dict(
            remote_id=reply.remote_id or job["remote_id"],
            cancellation_basis=undispatched or job["cancellation_basis"],
            hardware=reply.hardware or job["hardware"],
            software=reply.software or job["software"],
            outputs=outputs,
            remote_outputs=remote_outputs,
            billed_microusd=reply.billed_microusd
            if reply.billed_microusd is not None
            else job["billed_microusd"],
        )
        if job["state"] in TERMINAL and reply.state == "unknown":
            return ToolResult.text("No new confirmation from the worker")
        if reply.state != job["state"] or any(job[k] != v for k, v in changes.items()):
            append(reply.state, **changes)
        return ToolResult.text(job_id)

    policy = permissions()
    ctx = ToolContext(
        store=controls.store,
        session_id=None,
        actor=Actor.USER,
        project_id=ws.project_id,
        classification=ws.classification,
        permissions=policy,
        workdir=ws.root,
        cas=ws.cas(),
    )
    tool = ToolSpec(
        "compute_" + action,
        "Act on the recorded external job",
        run,
        permission,
        args_model=_Job,
        classification_floor=Classification.PUBLIC,
        target=lambda *_: destination,
    )
    result = await invoke(tool, {"job_id": job_id}, ctx)
    if result.is_error:
        raise ValueError(result.text())
    return show(controls, job_id)


def output(controls: ResearchControls, job_id: str, name: str):
    job = show(controls, job_id)
    if name in job["remote_outputs"]:
        raise ValueError(
            "Remote-only output: obtain the file from the authorized worker and verify its digest"
        )
    if name not in OUTPUTS or name not in job["outputs"]:
        raise ValueError("No collected output with this name")
    ref = DataRef.model_validate(job["outputs"][name])
    return controls.ws.cas().verified_path(ref.content_hash)


async def attach(controls: ResearchControls, job_id: str, sid: str) -> None:
    """Expose both verified products through the existing session viewers and bundle."""

    async def publish(args: _Job, ctx: ToolContext[None]) -> ToolResult:
        from bioquorum.core.enums import ArtifactKind

        events = controls.require_active_session(sid)
        if any(
            e.type == "compute_job_attached" and e.payload["job_id"] == args.job_id for e in events
        ):
            return ToolResult.text(job_id)
        job = show(controls, args.job_id)
        if set(job["outputs"]) != OUTPUTS:
            raise ValueError("Collect both verified outputs before attaching this job")
        items: list[ev.EventPayload] = [
            ev.ComputeJobAttached(
                project_id=controls.ws.project_id,
                job_id=job_id,
                source_revision=job["revision"],
                spec=job["spec"],
                hardware=job["hardware"],
                software=job["software"],
                target_alias=job["target"]["alias"],
                remote_id=job["remote_id"],
                outputs=job["outputs"],
            )
        ]
        for name, ref in job["outputs"].items():
            ctx.require_cas().verified_path(ref["content_hash"])
            items.append(
                ev.ArtifactVersionCreated(
                    project_id=controls.ws.project_id,
                    artifact_id=new_id(),
                    version_id=new_id(),
                    version=1,
                    name=name,
                    content_hash=ref["content_hash"],
                    kind=ArtifactKind.STRUCTURE if name.endswith(".cif") else ArtifactKind.DATASET,
                    description=f"Prediction output from compute job {job_id}",
                    event_range=(events[-1].seq, events[-1].seq),
                )
            )
        ctx.store.append_chain(
            items, session_id=sid, actor=Actor.USER, causation_id=ctx.requested_event_id
        )
        return ToolResult.text(job_id)

    await invoke_project(
        controls,
        ToolSpec(
            "attach_compute_job",
            "Attach immutable predictions",
            publish,
            PermissionClass.WRITE_FS,
            args_model=_Job,
        ),
        {"job_id": job_id},
    )


def compare(controls: ResearchControls, first: str, second: str) -> dict:
    """Report exact product and environment agreement across distinct submissions."""
    left, right = show(controls, first), show(controls, second)
    if first == second or left["spec"] != right["spec"]:
        raise ValueError("Choose two distinct jobs with the same frozen specification")
    targets = [ComputeTarget.model_validate(job["target"]).identity for job in (left, right)]
    if targets[0] == targets[1] and left["remote_id"] and left["remote_id"] == right["remote_id"]:
        raise ValueError("Both submissions point to the same external job")
    environment_match = None
    if all(job[k] for job in (left, right) for k in ("hardware", "software")):
        environment_match = all(left[k] == right[k] for k in ("hardware", "software"))
    files = {}
    for name in sorted(OUTPUTS):
        refs = [job["outputs"].get(name, {}).get("content_hash") for job in (left, right)]
        files[name] = {"hashes": refs, "match": refs[0] == refs[1] if all(refs) else None}
    matches = [item["match"] for item in files.values()]
    return {
        "jobs": [first, second],
        "spec_fingerprint": ComputeSpec.model_validate(left["spec"]).fingerprint,
        "environment_match": environment_match,
        "files": files,
        "outputs_match": None if None in matches else all(matches),
        "numerical_tolerance": "not_assessed",
        "gpu_nondeterminism": "not_assessed",
    }
