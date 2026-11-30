"""Durable structure-prediction requests and bounded worker replies (ADR-060)."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bioquorum.core.hashing import canonical_json, sha256_bytes
from bioquorum.core.refs import Sha256

Label = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]
Backend = Literal["local", "ssh", "slurm", "cloud"]
Action = Literal["submit", "inspect", "cancel", "collect"]
State = Literal[
    "planned",
    "dispatching",
    "unknown",
    "queued",
    "running",
    "completed",
    "cancelled",
    "preempted",
    "failed",
    "timed_out",
]
TERMINAL = frozenset({"completed", "cancelled", "failed", "preempted", "timed_out"})
MAX_INLINE_BYTES = 4 * 1024 * 1024
OUTPUTS = frozenset({"prediction.cif", "confidence.json"})


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ComputeSpec(Contract):
    model: Label
    weights_sha256: Sha256
    inputs: dict[Literal["sequence", "msa"], Sha256]
    msa_source: Label
    timeout_s: int = Field(ge=1, le=86400)

    @model_validator(mode="after")
    def require_inputs(self) -> Self:
        if set(self.inputs) != {"sequence", "msa"}:
            raise ValueError("Both the sequence and precomputed MSA must be registered")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_bytes(canonical_json(self.model_dump()))


class ComputeTarget(Contract):
    alias: Label
    backend: Backend
    instance: Label = "local"
    rate_microusd_s: int = Field(default=0, ge=0, le=10**9)
    budget_microusd: int = Field(default=0, ge=0, le=10**15)
    concurrency: int = Field(default=1, ge=1, le=128)
    enforced_timeout_s: int = Field(default=0, ge=0, le=86400)

    @model_validator(mode="after")
    def rates(self) -> Self:
        if self.backend == "cloud":
            if min(self.rate_microusd_s, self.budget_microusd, self.enforced_timeout_s) == 0:
                raise ValueError("Cloud needs a positive rate, hard deadline and budget")
        elif self.rate_microusd_s or self.budget_microusd:
            raise ValueError("Only metered cloud jobs may declare charges")
        return self

    @property
    def identity(self) -> str:
        return sha256_bytes(canonical_json([self.backend, self.alias, self.instance]))


class RemoteOutput(Contract):
    """The worker hashed this file. The project has not acquired or verified its bytes."""

    sha256: Sha256
    size: int = Field(gt=MAX_INLINE_BYTES)
    retrieval: Literal["authorized_worker_spool"]


class OutputBlob(Contract):
    sha256: Sha256
    size: int | None = Field(default=None, gt=0, le=MAX_INLINE_BYTES)
    content: str = Field(max_length=8 * 1024 * 1024)


class WorkerReply(Contract):
    job_id: str
    fingerprint: Sha256
    remote_id: Label | None = None
    preparation: Literal["staging", "ready", "cancelled", "retired_by_operator"] | None = None
    state: Literal[
        "unknown", "queued", "running", "completed", "cancelled", "preempted", "failed", "timed_out"
    ]
    hardware: Label | None = None
    software: Label | None = None
    outputs: dict[Literal["prediction.cif", "confidence.json"], OutputBlob | RemoteOutput] = Field(
        default_factory=dict
    )
    billed_microusd: int | None = Field(default=None, ge=0, le=10**15)

    @model_validator(mode="after")
    def validate_preparation(self) -> Self:
        if self.preparation and (
            self.state != ("unknown" if self.preparation in ("staging", "ready") else "cancelled")
            or self.remote_id is not None
            or self.hardware is not None
            or self.software is not None
            or self.outputs
            or self.billed_microusd is not None
        ):
            raise ValueError("A preparation receipt must precede scheduler dispatch")
        return self
