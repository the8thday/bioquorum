"""Shareable record locators and separately authorized institutional snapshots."""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, model_validator

from bioquorum.core.enums import Classification

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")]
SourceKind = Literal["database", "lims", "eln"]


class SourceMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source_id: Identifier
    source_instance: Identifier
    source_kind: SourceKind
    record_id: Identifier
    revision: Identifier
    revision_seq: Annotated[int, Field(strict=True, gt=0)]
    source_project_id: Identifier
    sample_id: Identifier
    sample_name: str = Field(min_length=1, max_length=128)
    collected_at: AwareDatetime
    unit: str | None = Field(max_length=64)
    classification: Classification
    status: Literal["active", "withdrawn"]
    retention: Literal["snapshot", "reference"]
    export_allowed: StrictBool
    verification: str = Field(min_length=1, max_length=300)
    filename: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")

    @model_validator(mode="after")
    def retainable(self) -> Self:
        if (
            self.status == "withdrawn" or not self.export_allowed
        ) and self.retention != "reference":
            raise ValueError("A restricted or withdrawn record requires reference-only handling")
        if self.retention == "reference" and self.filename is not None:
            raise ValueError("A reference has no retained filename")
        return self


class SourceSnapshot(SourceMetadata):
    content: bytes | None = Field(default=None, exclude=True, repr=False)

    @model_validator(mode="after")
    def included_content(self) -> Self:
        if self.retention == "snapshot":
            if self.content is None or not self.filename:
                raise ValueError("A retained snapshot needs content and a filename")
        elif self.content is not None:
            raise ValueError("Reference-only records have no snapshot bytes")
        return self
