"""Evidence and researcher attribution for externally reported measurements (ADR-066)."""

import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

from bioquorum.core.candidates import Description, Label, normalized_measure

FiniteNumber = Annotated[StrictInt | StrictFloat, Field(allow_inf_nan=False)]
ToleranceNumber = Annotated[FiniteNumber, Field(ge=0)]
ReportMode = Literal["table", "pdf", "scan"]


class ImportedMeasurement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    measurement_id: Label
    candidate_id: Label
    construct_id: Label | None = None
    batch_id: Label | None = None
    property_name: Label
    value: FiniteNumber
    unit: Label
    method: Label
    conditions: str = Field(default="", max_length=4000)
    locator: Description
    page: int | None = Field(default=None, ge=1, strict=True)
    # Quotes are literal evidence and must not be stripped or normalized in storage.
    quote: str | None = Field(default=None, min_length=1, max_length=4000)

    quote_start: int | None = Field(default=None, ge=0, strict=True)
    quote_end: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def check_quote_range(self) -> Self:
        if self.quote_start is None and self.quote_end is None:
            return self
        if (
            self.page is None
            or self.quote is None
            or self.quote_start is None
            or self.quote_end is None
            or self.quote_end - self.quote_start != len(" ".join(self.quote.split()))
        ):
            raise ValueError("The excerpt offsets must delimit the verified page text")
        return self


class AttributionDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    measurement_id: Label
    action: Literal["confirm", "correct", "exclude"]
    candidate_id: Label | None = None
    construct_id: Label | None = None
    batch_id: Label | None = None
    property_name: Label | None = None
    reason: Description | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        assignment = self.candidate_id or self.construct_id or self.batch_id or self.property_name
        if self.action == "correct" and not assignment:
            raise ValueError("Specify the corrected candidate or property")
        if self.action != "correct" and assignment:
            raise ValueError("Only a correction can change the attribution")
        if self.action != "confirm" and self.reason is None:
            raise ValueError("Record why this assignment was corrected or excluded")
        return self


_METHOD_ALIASES = {
    "surface plasmon resonance": "spr",
    "bio-layer interferometry": "bli",
    "biolayer interferometry": "bli",
    "enzyme-linked immunosorbent assay": "elisa",
}


def parse_measurement_number(raw: str) -> int | float:
    """Reject ambiguous spellings and decimals that would lose significant digits."""
    if (
        not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", raw)
        or len(raw) > 80
    ):
        raise ValueError("Value is not a finite unqualified decimal")
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        raise ValueError("Value is outside the supported numeric range") from None
    if "e" not in raw.lower() and "." not in raw:
        return int(raw)
    value = float(parsed)
    if not parsed.is_finite() or Decimal(str(value)) != parsed:
        raise ValueError("Numeric value cannot be stored without changing its digits")
    return value


def normalized_method(raw: str) -> str:
    name = " ".join(raw.casefold().split())
    return _METHOD_ALIASES.get(name, name)


def within_tolerance(
    a: dict, b_value: int | float, b_unit: str, tolerance: int | float, tolerance_unit: str
) -> bool:
    """Compare registered values on an explicitly supported common unit scale."""
    lhs, unit, ok = normalized_measure(a["value"], a["unit"])
    rhs, other_unit, other_ok = normalized_measure(b_value, b_unit)
    width, bound_unit, bound_ok = normalized_measure(tolerance, tolerance_unit)
    if not (ok and other_ok and bound_ok and unit == other_unit == bound_unit):
        raise ValueError("An explicit, compatible normalized unit is required for comparison")
    return abs(Decimal(lhs) - Decimal(rhs)) <= Decimal(width)


def independent_locations(a: dict, b: dict) -> bool:
    """Distinct positions in one source must identify two physical readouts."""
    if a.get("mode") != b.get("mode"):
        return False
    if a["mode"] == "table":
        rows = [re.fullmatch(r"(.+)!\$?[A-Z]+\$?([1-9][0-9]*)", r["locator"]) for r in (a, b)]
        first, second = rows
        return bool(first and second and first.groups() != second.groups())
    if a["mode"] == "pdf":
        if a["page"] != b["page"]:
            return True
        if any(r.get(k) is None for r in (a, b) for k in ("quote_start", "quote_end")):
            return False
        return a["quote_end"] <= b["quote_start"] or b["quote_end"] <= a["quote_start"]
    return False
