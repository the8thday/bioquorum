"""Public, immutable Python SDK records."""

from dataclasses import dataclass
from pathlib import Path


class SDKError(Exception):
    """A stable error code and credential-free explanation."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Session:
    id: str
    title: str
    archived: bool


@dataclass(frozen=True)
class Program:
    id: str
    name: str


@dataclass(frozen=True)
class Material:
    id: str
    material_id: str
    version: int
    name: str
    file_id: str | None
    sha256: str | None
    status: str


@dataclass(frozen=True)
class EvidenceValue:
    answer_id: str
    run_id: str
    name: str
    value: int | float | str
    unit: str | None


@dataclass(frozen=True)
class Permission:
    id: str
    permission: str
    target: str


@dataclass(frozen=True)
class Turn:
    id: str
    session_id: str
    status: str
    permissions: tuple[Permission, ...] = ()
    resume_checks: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class Usage:
    calls: int
    known_usd: float
    unknown_prices: int

    @property
    def cost_usd(self) -> float | None:
        return None if self.unknown_prices else self.known_usd


@dataclass(frozen=True)
class Bundle:
    id: str
    path: Path
