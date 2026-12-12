"""Event envelope and payload registry (ARCHITECTURE.md §5.2-5.3, ADR-002).

Every event type is a Pydantic model registered here with its ``event_type`` and
``schema_version``. The envelope stores the payload as a plain dict so storage never
depends on payload classes; ``Event.parsed()`` gives the typed payload back.

Adding an event type: subclass :class:`EventPayload`, set ``event_type``, decorate with
``@register``. Changing a payload incompatibly: bump ``schema_version`` on the new class,
keep the old class registered, and add an upgrader with ``@upgrader``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from bioquorum.core.candidates import Description, Label, MeasurementFields, normalize_regions
from bioquorum.core.comparison import ComparisonSpec
from bioquorum.core.compute import ComputeSpec, ComputeTarget, RemoteOutput
from bioquorum.core.compute import State as ComputeState
from bioquorum.core.enums import (
    Actor,
    ArtifactKind,
    ClaimKind,
    Classification,
    FindingStatus,
    ModelRole,
    OutputStream,
    PermissionClass,
    PermissionScope,
    Severity,
)
from bioquorum.core.hypotheses import HypothesisEdit
from bioquorum.core.ids import id_time, new_id, utc_now
from bioquorum.core.institution import SourceMetadata
from bioquorum.core.measured import (
    AttributionDecision,
    ImportedMeasurement,
    ReportMode,
    ToleranceNumber,
)
from bioquorum.core.messages import Message, OpaqueBytes, ToolResultPart
from bioquorum.core.refs import ClaimRef, DataRef, NamedValue, Sha256, VerifiedReduction
from bioquorum.core.selections import ArtifactSelection
from bioquorum.core.status import StatusTrigger, VerificationStatus
from bioquorum.core.verification import (
    EnvironmentLockKind,
    Tolerance,
    ValueComparison,
    VerificationOutcome,
)

# ----------------------------------------------------------------- registry


class EventPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    event_type: ClassVar[str]
    schema_version: ClassVar[int] = 1


_REGISTRY: dict[str, dict[int, type[EventPayload]]] = {}
_UPGRADERS: dict[tuple[str, int], Callable[[dict[str, Any]], dict[str, Any]]] = {}


def register[T: type[EventPayload]](cls: T) -> T:
    versions = _REGISTRY.setdefault(cls.event_type, {})
    if cls.schema_version in versions:
        raise ValueError(f"{cls.event_type} v{cls.schema_version} registered twice")
    versions[cls.schema_version] = cls
    return cls


def upgrader(event_type: str, from_version: int):
    """Register a function that converts payload dicts from ``from_version`` to the next."""

    def deco(fn: Callable[[dict[str, Any]], dict[str, Any]]):
        _UPGRADERS[(event_type, from_version)] = fn
        return fn

    return deco


def event_types() -> list[str]:
    return sorted(_REGISTRY)


def latest_version(event_type: str) -> int:
    return max(_REGISTRY[event_type])


def payload_class(event_type: str, schema_version: int | None = None) -> type[EventPayload]:
    versions = _REGISTRY[event_type]
    return versions[schema_version if schema_version is not None else max(versions)]


def upgrade_payload(
    event_type: str, schema_version: int, payload: dict[str, Any]
) -> dict[str, Any]:
    """Bring a stored payload dict up to the latest schema version."""
    latest = latest_version(event_type)
    if schema_version > latest:
        raise ValueError(
            f"Unsupported {event_type} schema version {schema_version} (latest {latest})"
        )
    while schema_version < latest:
        fn = _UPGRADERS.get((event_type, schema_version))
        if fn is None:
            raise KeyError(
                f"no upgrader for {event_type} v{schema_version} -> v{schema_version + 1}"
            )
        payload = fn(payload)
        schema_version += 1
    return payload


# ----------------------------------------------------------------- envelope


class Event(BaseModel):
    """The append-only unit of truth. ``session_id`` is None only for project-level events."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(default_factory=new_id)
    session_id: str | None
    seq: int = Field(ge=0, description="Per-session sequence assigned by storage")
    ts: datetime = Field(default_factory=utc_now)
    type: str
    schema_version: int = 1
    actor: Actor
    causation_id: str | None = None
    payload: dict[str, Any]

    @classmethod
    def build(
        cls,
        payload: EventPayload,
        *,
        session_id: str | None,
        seq: int,
        actor: Actor,
        causation_id: str | None = None,
        id: str | None = None,
        ts: datetime | None = None,
    ) -> Event:
        event_id = id or new_id()
        return cls(
            id=event_id,
            ts=ts or id_time(event_id),  # ts and id always agree -> replay order is unambiguous
            session_id=session_id,
            seq=seq,
            type=payload.event_type,
            schema_version=payload.schema_version,
            actor=actor,
            causation_id=causation_id,
            payload=payload.model_dump(mode="json"),
        )

    def parsed(self) -> EventPayload:
        """Typed payload at the latest schema version."""
        data = upgrade_payload(self.type, self.schema_version, self.payload)
        return payload_class(self.type).model_validate(data)


# ----------------------------------------------------------------- payloads: project & session


@register
class ProjectCreatedV1(EventPayload):
    event_type: ClassVar[str] = "project_created"
    project_id: str
    name: str
    root_dir: str
    data_dirs: list[str] = Field(default_factory=list)
    classification: Classification = Classification.INTERNAL
    model_policy: dict[str, Any] = Field(default_factory=dict)
    env_id: str | None = None


@register
class ProjectCreated(ProjectCreatedV1):
    schema_version: ClassVar[int] = 2
    recommended_agent: dict[str, Any] | None = None


@upgrader("project_created", 1)
def _legacy_project_defaults(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "recommended_agent": None}


@register
class ProgramCreated(EventPayload):
    event_type: ClassVar[str] = "program_created"
    project_id: str
    program_id: str
    name: str = Field(min_length=1, max_length=160)


@register
class ProgramUpdated(EventPayload):
    event_type: ClassVar[str] = "program_updated"
    project_id: str
    program_id: str
    name: str | None = Field(default=None, min_length=1, max_length=160)
    closed: bool = False

    @model_validator(mode="after")
    def one_change(self) -> Self:
        if (self.name is not None) == self.closed:
            raise ValueError("Choose one change to the program")
        return self


@register
class SessionAttached(EventPayload):
    event_type: ClassVar[str] = "session_attached"
    project_id: str
    program_id: str
    session_id: str


@register
class ConnectorChecked(EventPayload):
    event_type: ClassVar[str] = "connector_checked"
    project_id: str
    server: str
    status: str
    tools: int | None


@register
class InstitutionalReadAuthorized(EventPayload):
    """Clearance checked before storing any source project or sample identifiers."""

    event_type: ClassVar[str] = "institutional_read_authorized"
    project_id: str
    classification: Classification
    project_classification: Classification
    clearance: Classification


@register
class ProjectSettingsChanged(EventPayload):
    event_type: ClassVar[str] = "project_settings_changed"
    project_id: str
    prior_revision: str | None
    patch: dict[str, Any]


class ModelDisclosureDecision(EventPayload):
    project_id: str
    provider: str = Field(min_length=1)
    endpoint_host: str = Field(min_length=1, pattern=r"^[^\s/@?#\\]+$")
    classification: Classification
    prior_revision: str | None = None
    settings_revision: str | None = None


@register
class ModelDisclosureConsented(ModelDisclosureDecision):
    event_type: ClassVar[str] = "model_disclosure_consented"


@register
class ModelDisclosureRevoked(ModelDisclosureDecision):
    event_type: ClassVar[str] = "model_disclosure_revoked"


class LedgerEdit(EventPayload):
    project_id: str
    prior_revision: str | None


class CandidateLedgerEvent(LedgerEdit):
    candidate_id: Label


@register
class CandidateRegistered(CandidateLedgerEvent):
    event_type: ClassVar[str] = "candidate_registered"
    name: Label
    source: Description
    parent_ids: list[Label] = Field(default_factory=list, max_length=32)


@register
class CandidateAliasAdded(CandidateLedgerEvent):
    event_type: ClassVar[str] = "candidate_alias_added"
    alias_id: Label
    name: Label
    source: Description


@register
class CandidateStatusChanged(CandidateLedgerEvent):
    event_type: ClassVar[str] = "candidate_status_changed"
    status: Literal["active", "paused", "eliminated", "advanced"]
    reason: Description


@register
class CandidatesMerged(CandidateLedgerEvent):
    event_type: ClassVar[str] = "candidates_merged"
    target_id: Label
    reason: Description


@register
class CandidateSplit(CandidateLedgerEvent):
    event_type: ClassVar[str] = "candidate_split"
    reason: Description


@register
class ConstructRegistered(CandidateLedgerEvent):
    event_type: ClassVar[str] = "construct_registered"
    construct_id: Label
    material_version_id: Label | None = None
    format: Label
    chains: dict[str, str] = Field(min_length=1, max_length=32)
    variable_regions: dict[str, str] = Field(default_factory=dict, max_length=32)
    parent_ids: list[Label] = Field(default_factory=list, max_length=32)
    override_reason: Description | None = None

    @field_validator("chains", "variable_regions")
    @classmethod
    def normalized(cls, value: dict[str, str]) -> dict[str, str]:
        return normalize_regions(value)

    @model_validator(mode="after")
    def regions_in_chains(self) -> Self:
        if any(
            not any(region in chain for chain in self.chains.values())
            for region in self.variable_regions.values()
        ):
            raise ValueError("Every declared variable region must occur in a registered chain")
        return self


@register
class BatchRegistered(CandidateLedgerEvent):
    event_type: ClassVar[str] = "batch_registered"
    batch_id: Label
    construct_id: Label | None = None
    name: Label
    host: Label | None = None
    prepared_on: date | None = None
    supplier: Label | None = None
    material_version_id: Label


class CandidateMeasurement(CandidateLedgerEvent, MeasurementFields):
    """Candidate event with one evidence-bound value and its original units."""


@register
class CandidateMeasurementProposed(CandidateMeasurement):
    event_type: ClassVar[str] = "candidate_measurement_proposed"
    proposal_id: Label


@register
class CandidateMeasurementRecorded(CandidateMeasurement):
    event_type: ClassVar[str] = "candidate_measurement_recorded"
    measurement_id: Label
    proposal_id: Label | None = None


@register
class CandidateMeasurementAttributed(CandidateLedgerEvent):
    event_type: ClassVar[str] = "candidate_measurement_attributed"
    measurement_id: Label
    construct_id: Label | None = None
    batch_id: Label | None = None
    reason: Description


@register
class MeasuredMappingConfirmed(LedgerEdit):
    event_type: ClassVar[str] = "measured_mapping_confirmed"
    mapping_id: Label
    template: Label
    version: int = Field(ge=1, strict=True)
    sheet: str = Field(default="", max_length=180)
    columns: dict[Label, Label] = Field(min_length=1, max_length=16)
    defaults: dict[Label, Label] = Field(default_factory=dict, max_length=16)

    @model_validator(mode="after")
    def mapped_roles(self) -> Self:
        required_columns = {"candidate", "value"}
        constants = {"property", "unit", "method", "conditions"}
        known = required_columns | constants | {"construct", "batch"}
        if (
            not required_columns.issubset(self.columns)
            or set(self.columns) - known
            or set(self.defaults) - constants
            or set(self.columns) & set(self.defaults)
            or not {"property", "unit", "method"}.issubset(
                self.columns.keys() | self.defaults.keys()
            )
            or len(set(self.columns.values())) != len(self.columns)
        ):
            raise ValueError("Provide distinct mapped headers and one source per required field")
        return self


@register
class MeasuredReportImported(LedgerEdit):
    event_type: ClassVar[str] = "measured_report_imported"
    import_id: Label
    material_version_id: Label
    source_hash: Sha256
    mode: ReportMode
    mapping_id: Label | None = None
    request_key: Label | None = None
    rows: list[ImportedMeasurement] = Field(max_length=2000)
    rejected: list[Description] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def source_locations(self) -> Self:
        if (self.mode == "table") != bool(self.mapping_id):
            raise ValueError("Only a table import binds a confirmed column mapping")
        for row in self.rows:
            if self.mode == "pdf":
                if not row.page or not (row.quote and row.quote.strip()):
                    raise ValueError("A PDF import requires the verified page and exact quote")
            elif row.page is not None or row.quote is not None:
                raise ValueError("Only a verified text PDF can carry a quoted page")
        return self


@register
class MeasuredAttributionReviewedV1(LedgerEdit):
    event_type: ClassVar[str] = "measured_attribution_reviewed"
    import_id: Label
    decisions: list[AttributionDecision] = Field(min_length=1, max_length=2000)


@register
class MeasuredAttributionReviewed(MeasuredAttributionReviewedV1):
    """Property-only corrections leave the original identity intact."""

    schema_version: ClassVar[int] = 2


@upgrader("measured_attribution_reviewed", 1)
def _legacy_attribution(payload: dict[str, Any]) -> dict[str, Any]:
    # Only the projection semantics changed. Keep the original envelope version on replay.
    return payload


@register
class MeasuredRecalculationLinked(LedgerEdit):
    event_type: ClassVar[str] = "measured_recalculation_linked"
    measurement_id: Label
    raw_material_version_id: Label
    run_id: Label
    value_name: Label
    tolerance: ToleranceNumber
    tolerance_unit: Label


@register
class MeasuredAgreementChecked(LedgerEdit):
    event_type: ClassVar[str] = "measured_agreement_checked"
    measurement_id: Label
    other_measurement_id: Label
    tolerance: ToleranceNumber
    tolerance_unit: Label
    orthogonal_reason: Description | None = None


class StaleDisclosureError(ValueError):
    """A newer disclosure decision superseded the one being acted on."""


@register
class ModelDisclosureInvalidated(EventPayload):
    event_type: ClassVar[str] = "model_disclosure_invalidated"
    project_id: str
    provider: str
    grant_id: str
    endpoint_host: str = Field(min_length=1, pattern=r"^[^\s/@?#\\]+$")
    observed_host: str = Field(min_length=1, pattern=r"^[^\s/@?#\\]+$")


@register
class ProjectNoteSaved(EventPayload):
    event_type: ClassVar[str] = "project_note_saved"
    project_id: str
    editor_session_id: str
    prior_revision: str | None
    body: str = Field(max_length=6000)
    draft_event_id: str | None = None


@register
class ProjectNoteDrafted(EventPayload):
    event_type: ClassVar[str] = "project_note_drafted"
    project_id: str
    prior_revision: str | None
    body: str = Field(max_length=6000)


@register
class SessionCreated(EventPayload):
    event_type: ClassVar[str] = "session_created"
    project_id: str
    title: str


@register
class SessionForked(EventPayload):
    event_type: ClassVar[str] = "session_forked"
    project_id: str
    parent_session_id: str
    forked_at_seq: int
    title: str


@register
class SessionTitleSet(EventPayload):
    event_type: ClassVar[str] = "session_title_set"
    title: str


@register
class SessionArchived(EventPayload):
    event_type: ClassVar[str] = "session_archived"


@register
class SessionUnarchived(EventPayload):
    event_type: ClassVar[str] = "session_unarchived"


# ----------------------------------------------------------------- conversation & model


@register
class TurnRequestedV1(EventPayload):
    event_type: ClassVar[str] = "turn_requested"
    question: str
    plan_id: str | None = None


@register
class TurnRequestedV2(TurnRequestedV1):
    schema_version: ClassVar[int] = 2
    worker_model: str | None = None


class TurnReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["answer", "claim", "value", "figure", "source", "run", "activity", "artifact"]
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(default="", max_length=128)
    excerpt: str = Field(default="", max_length=2000)

    selection: ArtifactSelection | None = None

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if (self.selection is not None) != (self.kind == "artifact"):
            raise ValueError("An artifact reference requires a selection")
        if bool(self.name) != (self.kind in {"value", "figure"}):
            raise ValueError("Only values and figures require a record name")
        if self.excerpt and self.kind not in {"answer", "source", "artifact"}:
            raise ValueError("Only answers, sources and artifact selections accept an excerpt")
        return self


@register
class TurnRequestedV3(TurnRequestedV2):
    schema_version: ClassVar[int] = 3
    references: list[TurnReference] = Field(default_factory=list, max_length=8)


@register
class TurnRequestedV4(TurnRequestedV3):
    schema_version: ClassVar[int] = 4
    attachments: list[str] = Field(default_factory=list, max_length=8)


ReasoningEffort = Literal["low", "medium", "high"]
PermissionMode = Literal["ask", "auto", "full"]


@register
class TurnRequestedV5(TurnRequestedV4):
    """v5 (ADR-051): the researcher's reasoning effort for the worker; None = provider default."""

    schema_version: ClassVar[int] = 5
    reasoning_effort: ReasoningEffort | None = None


@register
class TurnRequestedV6(TurnRequestedV5):
    """v6 (ADR-052): the researcher's permission mode for this turn; None = ask."""

    schema_version: ClassVar[int] = 6
    permission_mode: PermissionMode | None = None


@register
class TurnRequested(TurnRequestedV6):
    """v7 (ADR-061): a caller may identify a retry before it receives the turn ID."""

    schema_version: ClassVar[int] = 7
    request_id: str | None = Field(default=None, pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


@upgrader("turn_requested", 6)
def _turn_without_request_id(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "request_id": None}


@upgrader("turn_requested", 5)
def _turn_permission_mode_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "permission_mode": None}


@upgrader("turn_requested", 4)
def _turn_effort_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "reasoning_effort": None}


@upgrader("turn_requested", 3)
def _turn_files_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "attachments": []}


@upgrader("turn_requested", 2)
def _turn_references_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "references": []}


@upgrader("turn_requested", 1)
def _turn_worker_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "worker_model": None}


@register
class TurnStarted(EventPayload):
    event_type: ClassVar[str] = "turn_started"
    turn_id: str


@register
class TurnResumed(EventPayload):
    event_type: ClassVar[str] = "turn_resumed"
    turn_id: str
    checked_calls: list[str] = Field(default_factory=list)


@register
class TurnFinishedV1(EventPayload):
    event_type: ClassVar[str] = "turn_finished"
    turn_id: str
    outcome: Literal["completed", "failed", "interrupted", "declined"]
    error: str = ""


TurnErrorCode = Literal["policy_denied", "research_failed"]


@register
class TurnFinished(TurnFinishedV1):
    """Record the failure category separately from the redacted display message."""

    schema_version: ClassVar[int] = 2
    error_code: TurnErrorCode | None = None


@upgrader("turn_finished", 1)
def _turn_without_error_code(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "error_code": None}


@register
class UserMessage(EventPayload):
    event_type: ClassVar[str] = "user_message"
    message: Message


@register
class AssistantMessage(EventPayload):
    event_type: ClassVar[str] = "assistant_message"
    message: Message
    model_call_id: str | None = None
    provider_raw: OpaqueBytes | None = Field(default=None, description="Debug only (ADR-003)")


@register
class ModelRouteFallback(EventPayload):
    event_type: ClassVar[str] = "model_route_fallback"
    role: ModelRole
    previous: str
    next_model: str


class RoleScore(BaseModel):
    correct: int = Field(ge=0)
    total: int = Field(gt=0)
    failed: int = Field(ge=0)


@register
class ModelEvaluated(EventPayload):
    event_type: ClassVar[str] = "model_evaluated"
    project_id: str
    model: str
    evaluation_id: str
    scores: dict[str, RoleScore]
    protocol: Literal["role-checks-v1"] = "role-checks-v1"
    responses: dict[str, list[str | None]] = Field(default_factory=dict)


@register
class ModelCallStartedV1(EventPayload):
    event_type: ClassVar[str] = "model_call_started"
    call_id: str
    provider: str
    model: str
    role: ModelRole
    classification: Classification


@register
class ModelCallStartedV2(ModelCallStartedV1):
    """v2 (ADR-051): the reasoning effort actually sent; None = provider default."""

    schema_version: ClassVar[int] = 2
    reasoning_effort: Literal["low", "medium", "high"] | None = None


@upgrader("model_call_started", 1)
def _model_call_effort_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "reasoning_effort": None}


@register
class ModelCallStarted(ModelCallStartedV2):
    """v3 (ADR-065): the exact owner grant used for a restricted disclosure."""

    schema_version: ClassVar[int] = 3
    disclosure_consent_id: str | None = None


@upgrader("model_call_started", 2)
def _model_call_consent_default(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "disclosure_consent_id": None}


@register
class ModelCallFinished(EventPayload):
    event_type: ClassVar[str] = "model_call_finished"
    call_id: str
    provider: str
    model: str
    role: ModelRole
    classification: Classification
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    cost_known: bool = False
    latency_ms: int = 0
    provider_raw: OpaqueBytes | None = None


@register
class ModelCallFailed(EventPayload):
    event_type: ClassVar[str] = "model_call_failed"
    call_id: str
    provider: str
    model: str
    role: ModelRole
    error: str


# ----------------------------------------------------------------- tools


@register
class ToolCallRequested(EventPayload):
    event_type: ClassVar[str] = "tool_call_requested"
    call_id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    permission: PermissionClass


@register
class ToolCallFinished(EventPayload):
    event_type: ClassVar[str] = "tool_call_finished"
    call_id: str
    tool: str
    result: ToolResultPart
    duration_ms: int = 0


@register
class ToolCallFailed(EventPayload):
    event_type: ClassVar[str] = "tool_call_failed"
    call_id: str
    tool: str
    error: str


# ----------------------------------------------------------------- plan & permission


@register
class PlanDrafted(EventPayload):
    event_type: ClassVar[str] = "plan_drafted"
    model: str
    question: str
    steps: list[str] = Field(min_length=1, max_length=12)


@register
class PlanProposed(EventPayload):
    event_type: ClassVar[str] = "plan_proposed"
    plan_id: str
    steps: list[str]


@register
class PlanApproved(EventPayload):
    event_type: ClassVar[str] = "plan_approved"
    plan_id: str


@register
class PlanStepDone(EventPayload):
    event_type: ClassVar[str] = "plan_step_done"
    plan_id: str
    step_index: int = Field(ge=0)


@register
class PlanDeviation(EventPayload):
    event_type: ClassVar[str] = "plan_deviation"
    plan_id: str
    reason: str
    change: str


@register
class PlanAbandoned(EventPayload):
    event_type: ClassVar[str] = "plan_abandoned"
    plan_id: str
    reason: str = ""


@register
class PermissionRequested(EventPayload):
    event_type: ClassVar[str] = "permission_requested"
    request_id: str
    permission: PermissionClass
    target: str
    reason: str = ""


@register
class PermissionDecided(EventPayload):
    event_type: ClassVar[str] = "permission_decided"
    request_id: str
    permission: PermissionClass
    target: str
    granted: bool
    scope: PermissionScope | None = None


@register
class SessionPermissionsReset(EventPayload):
    """Ends every session-scoped grant decided earlier in this session (ADR-051)."""

    event_type: ClassVar[str] = "session_permissions_reset"


# ----------------------------------------------------------------- runs


@register
class RunStartedV1(EventPayload):
    event_type: ClassVar[str] = "run_started"
    run_id: str
    kernel_id: str
    language: str = "python"
    code: str
    code_hash: str
    env_lock_hash: str | None = None
    input_paths: list[str] = Field(default_factory=list)
    environment: str | None = None
    synthetic: bool = False
    verification_run: bool = False
    inputs: list[DataRef] = Field(default_factory=list)
    # Kernel isolation: "bwrap", "bwrap+net", "seatbelt" or "none" (ADR-017/026). None = recorded
    # before isolation existed.
    isolation: str | None = None


@register
class RunStarted(RunStartedV1):
    schema_version: ClassVar[int] = 2
    env_lock_kind: EnvironmentLockKind | None = None


@upgrader("run_started", 1)
def _legacy_run_lock(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "env_lock_kind": None}


@register
class RunOutput(EventPayload):
    event_type: ClassVar[str] = "run_output"
    run_id: str
    stream: OutputStream
    text: str | None = None
    ref: DataRef | None = None


@register
class LineageObserved(EventPayload):
    event_type: ClassVar[str] = "lineage_observed"
    run_id: str
    path: str
    direction: Literal["input", "output"]
    function: str
    post_run_hash: str | None = None


@register
class RunFinishedV1(EventPayload):
    event_type: ClassVar[str] = "run_finished"
    run_id: str
    outputs: list[DataRef] = Field(default_factory=list)
    stdout_ref: DataRef | None = None
    run_key: str
    values: list[NamedValue] = Field(
        default_factory=list, description="Declared with bq.value() (ADR-014)"
    )


@register
class RunFinished(RunFinishedV1):
    schema_version: ClassVar[int] = 2
    reduction: VerifiedReduction | None = None


@upgrader("run_finished", 1)
def _legacy_reduction(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "reduction": None}


@register
class RunFailed(EventPayload):
    event_type: ClassVar[str] = "run_failed"
    run_id: str
    error: str


@register
class RunCancelled(EventPayload):
    event_type: ClassVar[str] = "run_cancelled"
    run_id: str


@register
class RunTimedOut(EventPayload):
    event_type: ClassVar[str] = "run_timed_out"
    run_id: str
    timeout_s: float


# ----------------------------------------------------------------- artifacts & claims


@register
class FileRegistered(EventPayload):
    event_type: ClassVar[str] = "file_registered"
    project_id: str
    file_id: str
    filename: str
    path: str
    ref: DataRef
    classification: Classification
    source: Literal["user_upload"] = "user_upload"


MaterialKind = Literal["experimental_data", "vendor_delivery", "literature", "other"]


class MaterialChange(EventPayload):
    project_id: str
    program_id: str


@register
class InstitutionalRevisionImportedV1(MaterialChange):
    event_type: ClassVar[str] = "institutional_revision_imported"
    classification: Classification
    metadata: SourceMetadata
    prior_version_id: str | None
    ref: DataRef | None = None
    input_path: str | None = Field(
        default=None, pattern=r"^institution-[A-Za-z0-9_-]+(?:\.[a-z0-9]{1,12})?$"
    )

    @model_validator(mode="after")
    def coherent_source(self) -> Self:
        available = self.metadata.retention == "snapshot"
        if (
            (self.ref is not None) != available
            or (self.input_path is not None) != available
            or self.classification != self.metadata.classification
            or (available and not self.metadata.filename)
        ):
            raise ValueError("The institutional snapshot does not match its retention or clearance")
        return self


@register
class InstitutionalRevisionImported(InstitutionalRevisionImportedV1):
    schema_version: ClassVar[int] = 2


@register
class MaterialRegistered(MaterialChange):
    event_type: ClassVar[str] = "material_registered"
    upload_event_id: str
    kind: MaterialKind
    source: str = Field(min_length=1, max_length=1200)


@register
class MaterialSupersededV1(MaterialChange):
    event_type: ClassVar[str] = "material_superseded"
    prior_version_id: str
    upload_event_id: str
    source: str = Field(min_length=1, max_length=1200)
    reason: str = Field(min_length=1, max_length=1200)


@register
class MaterialSuperseded(MaterialSupersededV1):
    schema_version: ClassVar[int] = 2


@register
class MaterialWithdrawnV1(MaterialChange):
    event_type: ClassVar[str] = "material_withdrawn"
    version_id: str
    reason: str = Field(min_length=1, max_length=1200)


@register
class MaterialWithdrawn(MaterialWithdrawnV1):
    schema_version: ClassVar[int] = 2


@upgrader("institutional_revision_imported", 1)
@upgrader("material_superseded", 1)
@upgrader("material_withdrawn", 1)
def _legacy_material_revision(payload: dict[str, Any]) -> dict[str, Any]:
    # V2 also invalidates ledgers without imports. Archived V1 events keep their original effect.
    return payload


class MaterialReview(EventPayload):
    project_id: str
    program_id: str
    material_version_id: str


@register
class ClaimReviewFlagged(MaterialReview):
    event_type: ClassVar[str] = "claim_review_flagged"
    claim_id: str


@register
class ClaimReviewCleared(MaterialReview):
    event_type: ClassVar[str] = "claim_review_cleared"
    claim_id: str
    recompute_id: str
    replacement_claim_id: str


@register
class RecomputeStarted(MaterialReview):
    event_type: ClassVar[str] = "recompute_started"
    recompute_id: str
    session_id: str
    replacement_version_id: str
    run_ids: list[str]
    claim_ids: list[str]


class RecomputedClaim(BaseModel):
    old_claim_id: str
    new_claim_id: str | None = None
    review_cleared: bool = False


@register
class RecomputeFinished(MaterialReview):
    event_type: ClassVar[str] = "recompute_finished"
    recompute_id: str
    status: Literal["completed", "failed"]
    reason: str = ""
    run_map: dict[str, str] = Field(default_factory=dict)
    comparisons: list[RecomputedClaim] = Field(default_factory=list)


@register
class ArtifactVersionCreated(EventPayload):
    event_type: ClassVar[str] = "artifact_version_created"
    artifact_id: str
    version_id: str
    project_id: str
    name: str
    kind: ArtifactKind
    version: int = Field(ge=1)
    parent_version_id: str | None = None
    content_hash: str
    run_id: str | None = None
    event_range: tuple[int, int]
    description: str = ""


@register
class ArtifactStatusChanged(EventPayload):
    event_type: ClassVar[str] = "artifact_status_changed"
    version_id: str
    from_status: VerificationStatus
    to_status: VerificationStatus
    trigger: StatusTrigger
    reason: str = ""
    finding_id: str | None = None
    rerun_id: str | None = None


@register
class ClaimExtracted(EventPayload):
    event_type: ClassVar[str] = "claim_extracted"
    claim_id: str
    source_event_id: str
    text: str
    kind: ClaimKind
    refs: list[ClaimRef] = Field(default_factory=list)


@register
class ClaimStatusChanged(EventPayload):
    event_type: ClassVar[str] = "claim_status_changed"
    claim_id: str
    from_status: VerificationStatus
    to_status: VerificationStatus
    trigger: StatusTrigger
    reason: str = ""
    finding_id: str | None = None
    rerun_id: str | None = None


# ----------------------------------------------------------------- review & reproduction


@register
class ReviewStarted(EventPayload):
    event_type: ClassVar[str] = "review_started"
    review_id: str
    reviewer_model: str
    target_event_id: str


@register
class ReviewFinding(EventPayload):
    event_type: ClassVar[str] = "review_finding"
    review_id: str
    finding_id: str
    claim_id: str | None = None
    artifact_version_id: str | None = None
    check: str
    severity: Severity
    evidence: str
    reviewer_model: str


@register
class ReviewFinished(EventPayload):
    event_type: ClassVar[str] = "review_finished"
    review_id: str
    finding_count: int = Field(ge=0)
    claim_count: int | None = Field(default=None, ge=0)
    limitations: list[str] = Field(default_factory=list)


@register
class FindingResolved(EventPayload):
    event_type: ClassVar[str] = "finding_resolved"
    finding_id: str
    status: FindingStatus
    note: str = ""


@register
class RerunStarted(EventPayload):
    event_type: ClassVar[str] = "rerun_started"
    rerun_id: str
    artifact_version_id: str | None = None
    run_ids: list[str]
    claim_id: str | None = None


@register
class RerunFinished(EventPayload):
    event_type: ClassVar[str] = "rerun_finished"
    rerun_id: str
    artifact_version_id: str | None = None
    matched: bool
    details: dict[str, Any] = Field(default_factory=dict)


@register
class ReplicationStarted(EventPayload):
    event_type: ClassVar[str] = "replication_started"
    replication_id: str
    claim_id: str
    blind_session_id: str
    question: str
    definitions: dict[str, str]
    tolerance: Tolerance
    estimated_usd: float
    max_estimated_usd: float


@register
class ReplicationFinished(EventPayload):
    event_type: ClassVar[str] = "replication_finished"
    replication_id: str
    claim_id: str
    outcome: VerificationOutcome
    comparisons: list[ValueComparison] = Field(default_factory=list)
    note: str = ""


@register
class BundleExported(EventPayload):
    event_type: ClassVar[str] = "bundle_exported"
    bundle_id: str
    path: str
    manifest_hash: str
    run_ids: list[str] | None = None
    claim_ids: list[str] | None = None


# ----------------------------------------------------------------- compaction & errors


@register
class ExplorationStopped(EventPayload):
    event_type: ClassVar[str] = "exploration_stopped"
    reason: str


class LiteratureExcerpt(BaseModel):
    call_id: str
    source_event_id: str
    tool: str
    text: str = Field(min_length=12, max_length=360)
    identifier: str | None = None


@register
class LiteratureStarted(EventPayload):
    event_type: ClassVar[str] = "literature_started"
    task_id: str
    parent_call_id: str
    question: str = Field(max_length=1200)
    prefetched: bool = False


@register
class LiteratureFinished(EventPayload):
    event_type: ClassVar[str] = "literature_finished"
    task_id: str
    parent_call_id: str
    outcome: Literal["completed", "inconclusive", "cancelled"]
    prefetched: bool = False
    summary: str = Field(default="", max_length=1200)
    sources: list[LiteratureExcerpt] = Field(default_factory=list, max_length=4)
    reason: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_known: bool = False
    priced_calls: int = 0
    model_calls: int = 0
    failed_calls: int = 0


@register
class SubtaskStarted(LiteratureStarted):
    event_type: ClassVar[str] = "subtask_started"
    specialist: str | None = None


@register
class SubtaskFinished(LiteratureFinished):
    event_type: ClassVar[str] = "subtask_finished"


@register
class ContextCompacted(EventPayload):
    event_type: ClassVar[str] = "context_compacted"
    from_seq: int
    to_seq: int
    summary: str
    summarizer_model: str
    manual: bool = False


@register
class ErrorOccurred(EventPayload):
    event_type: ClassVar[str] = "error"
    where: str
    error: str
    policy_violation: bool = False


@register
class CoveragePlanned(EventPayload):
    event_type: ClassVar[str] = "coverage_planned"
    topics: dict[str, str]


@register
class CoverageUpdated(EventPayload):
    event_type: ClassVar[str] = "coverage_updated"
    assignments: dict[str, str]  # recorded call IDs to declared topic names


@register
class CoverageClosed(EventPayload):
    event_type: ClassVar[str] = "coverage_closed"
    gaps: list[str]
    decisive: str


@register
class FirstPassStarted(EventPayload):
    event_type: ClassVar[str] = "first_pass_started"


@register
class ClarificationRequested(EventPayload):
    event_type: ClassVar[str] = "clarification_requested"
    question: str = Field(min_length=1, max_length=400)
    assumption: str = Field(min_length=1, max_length=500)


@register
class ClarificationAnswered(EventPayload):
    event_type: ClassVar[str] = "clarification_answered"
    request_id: str
    turn_id: str


class DecisionClaim(BaseModel):
    """An immutable citation to a particular claim and its trust event."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    session_id: str
    source_event_id: str
    revision: str
    text: str
    status: VerificationStatus


@register
class HypothesisRankingRecorded(EventPayload):
    event_type: ClassVar[str] = "hypothesis_ranking_recorded"
    project_id: str
    program_id: str
    hypothesis_id: str
    round: int = Field(ge=1, le=12)
    edit: HypothesisEdit


@register
class DecisionRecorded(EventPayload):
    event_type: ClassVar[str] = "decision_recorded"
    project_id: str
    program_id: str
    decision_id: str
    text: str = Field(min_length=1, max_length=4000)
    claims: list[DecisionClaim] = Field(min_length=1, max_length=100)


@register
class DecisionRevised(DecisionRecorded):
    event_type: ClassVar[str] = "decision_revised"
    prior_revision: str


@register
class ProgramBundleExported(EventPayload):
    event_type: ClassVar[str] = "program_bundle_exported"
    project_id: str
    program_id: str
    bundle_id: str
    material_version_ids: list[str]
    session_bundle_ids: list[str]
    manifest_hash: str


@register
class ComparisonPlanned(EventPayload):
    event_type: ClassVar[str] = "comparison_planned"
    comparison_id: str
    spec: ComparisonSpec
    source: RunStarted
    prefix_run_ids: list[str] = Field(default_factory=list)
    frozen_inputs: dict[str, DataRef] = Field(default_factory=dict)


@register
class ComparisonArmStarted(EventPayload):
    event_type: ClassVar[str] = "comparison_arm_started"
    comparison_id: str
    arm: int = Field(ge=0)
    attempt_id: str
    session_id: str


@register
class ComparisonArmFinished(EventPayload):
    event_type: ClassVar[str] = "comparison_arm_finished"
    comparison_id: str
    arm: int = Field(ge=0)
    attempt_id: str
    run_id: str | None
    error: str | None = Field(default=None, min_length=1, max_length=2000)
    elapsed_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def outcome(self) -> Self:
        if self.run_id is None and self.error is None:
            raise ValueError("An arm must record a run or an execution failure")
        return self


@register
class ComputeJobPlanned(EventPayload):
    event_type: ClassVar[str] = "compute_job_planned"
    project_id: str
    job_id: str
    spec: ComputeSpec
    target: ComputeTarget


@register
class ComputeJobUpdatedV1(EventPayload):
    event_type: ClassVar[str] = "compute_job_updated"
    project_id: str
    job_id: str
    prior_revision: str
    state: ComputeState
    remote_id: str | None = None
    hardware: str | None = None
    software: str | None = None
    outputs: dict[str, DataRef] = Field(default_factory=dict)
    remote_outputs: dict[str, RemoteOutput] = Field(default_factory=dict)
    billed_microusd: int | None = Field(default=None, ge=0)


@register
class ComputeJobUpdated(ComputeJobUpdatedV1):
    schema_version: ClassVar[int] = 2
    cancellation_basis: Literal["worker_before_dispatch", "worker_operator_attestation"] | None = (
        None
    )


@upgrader("compute_job_updated", 1)
def _compute_cancellation_basis(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "cancellation_basis": None}


@register
class ComputeJobAttached(EventPayload):
    event_type: ClassVar[str] = "compute_job_attached"
    project_id: str
    job_id: str
    source_revision: str
    spec: ComputeSpec
    hardware: str
    software: str
    target_alias: str
    remote_id: str
    outputs: dict[str, DataRef]
