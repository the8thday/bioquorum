"""Candidate property inputs and sequence comparison on explicitly declared variable regions."""

from decimal import Decimal
from difflib import SequenceMatcher
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StringConstraints,
    model_validator,
)

from bioquorum.core.hashing import canonical_json, sha256_bytes

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]
_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWYBXZJUO")


class LedgerRevisionConflictError(ValueError):
    """A second writer advanced the project ledger after it was read."""


class MeasurementFields(BaseModel):
    """Evidence and attribution required for a single measurement or proposal."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    candidate_id: Label
    construct_id: Label | None = None
    batch_id: Label | None = None
    property_name: Label
    value: StrictInt | StrictFloat = Field(allow_inf_nan=False)
    unit: Label
    method: Label
    conditions: str = Field(default="", max_length=4000)
    material_version_id: Label | None = None
    run_id: Label | None = None
    locator: Description = Field(description="Material location or exact run value name.")
    kind: Literal["measured", "predicted", "computed"] = "measured"

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if (self.material_version_id is None) == (self.run_id is None):
            raise ValueError("Bind exactly one source material version or successful run")
        return self


def normalize_regions(sequences: dict[str, str]) -> dict[str, str]:
    """Normalize whitespace and case, preserving each explicitly named sequence."""
    if len(sequences) > 32:
        raise ValueError("Too many chains or regions for one construct")
    out: dict[str, str] = {}
    for label, raw in sequences.items():
        name = label.strip()
        sequence = "".join(raw.split()).upper()
        if not name or len(name) > 80 or name in out:
            raise ValueError("Use distinct nonempty names for each chain or region")
        if not sequence or len(sequence) > 10000 or set(sequence) - _AMINO_ACIDS:
            raise ValueError("Supply amino acid sequences without numbering or gaps")
        out[name] = sequence
    return out


def construct_hash(format_name: str, chains: dict[str, str]) -> str:
    content = {"format": format_name.strip().casefold(), "chains": normalize_regions(chains)}
    return sha256_bytes(canonical_json(content))


def variable_differences(parent: dict[str, str], child: dict[str, str]) -> list[dict]:
    """Return sequence edits at 1-based parent positions, without inferring domain numbering."""
    parent, child = normalize_regions(parent), normalize_regions(child)
    result = []
    for name in sorted(parent.keys() | child.keys()):
        old, new = parent.get(name, ""), child.get(name, "")
        if old == new:
            continue
        if len(old) == len(new):
            edits = [(i, a, b) for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b]
        else:
            matcher = SequenceMatcher(None, old, new, autojunk=False)
            edits = [
                (old_start, old[old_start:old_end], new[new_start:new_end])
                for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes()
                if tag != "equal"
            ]
        result.extend(
            {"region": name, "start": i + 1, "previous": a, "replacement": b} for i, a, b in edits
        )
    return result


def compare_variable_regions(parent: dict[str, str], child: dict[str, str]) -> list[dict] | None:
    """Compare only complete, matching sets of explicitly named regions."""
    if not parent or parent.keys() != child.keys():
        return None
    return variable_differences(parent, child)


_UNIT_SCALES = {
    "1": ("1", 0),
    "M": ("nM", 9),
    "mM": ("nM", 6),
    "uM": ("nM", 3),
    "nM": ("nM", 0),
    "pM": ("nM", -3),
    "g/L": ("mg/mL", 0),
    "mg/mL": ("mg/mL", 0),
    "ug/mL": ("mg/mL", -3),
    "mg/L": ("mg/mL", -3),
    "ng/mL": ("mg/mL", -6),
}


def normalized_measure(value: int | float, unit: str) -> tuple[str, str, bool]:
    """Keep undeclared scales intact and mark them as unnormalized."""
    scale = _UNIT_SCALES.get(unit.replace("µ", "u").replace("μ", "u"))
    standard, power = scale or (unit, 0)
    number = Decimal(str(value))
    digits = number.as_tuple()
    # Values are finite. Shifting the decimal point this way does not round long integers.
    shifted = Decimal((digits.sign, digits.digits, int(digits.exponent) + power))
    return format(shifted, "f"), standard, scale is not None
