"""Immutable snapshots of the application candidate ledger for notebook readers."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

type LedgerValue = (
    str | int | float | bool | tuple[LedgerValue, ...] | Mapping[str, LedgerValue] | None
)
type LedgerRow = Mapping[str, LedgerValue]


def _freeze(value: Any) -> LedgerValue:
    if isinstance(value, dict):
        return freeze_row(value)
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    raise TypeError("Unsupported value in candidate ledger")


def freeze_row(row: dict) -> LedgerRow:
    return MappingProxyType({key: _freeze(value) for key, value in row.items()})


@dataclass(frozen=True)
class CandidateLedger:
    revision: str | None
    candidates: tuple[LedgerRow, ...]
    constructs: tuple[LedgerRow, ...]
    batches: tuple[LedgerRow, ...]
    aliases: tuple[LedgerRow, ...]
    measurements: tuple[LedgerRow, ...]
    proposals: tuple[LedgerRow, ...]
    alias_conflicts: tuple[LedgerRow, ...]
    sequence_conflicts: tuple[LedgerRow, ...]

    mappings: tuple[LedgerRow, ...] = ()
    imports: tuple[LedgerRow, ...] = ()

    @classmethod
    def from_snapshot(cls, view: dict) -> "CandidateLedger":
        def rows(key: str) -> tuple[LedgerRow, ...]:
            return tuple(freeze_row(row) for row in view[key])

        return cls(
            revision=view["revision"],
            candidates=rows("candidates"),
            constructs=rows("constructs"),
            batches=rows("batches"),
            aliases=rows("aliases"),
            measurements=rows("measurements"),
            proposals=rows("proposals"),
            alias_conflicts=rows("alias_conflicts"),
            sequence_conflicts=rows("sequence_conflicts"),
            mappings=rows("mappings"),
            imports=rows("imports"),
        )
