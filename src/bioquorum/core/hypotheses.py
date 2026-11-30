"""Researcher-authored competing predictions, distinct from verified findings."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1, max_length=2000)]
EventID = Annotated[str, Field(pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")]
References = Annotated[list[EventID], Field(max_length=16)]
StopReason = Literal[
    "round_limit", "budget", "no_discriminating_observation", "needs_samples", "researcher"
]


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    key: Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]
    title: Text
    prediction: Text
    support: References
    counterevidence: References
    strongest_counterargument: Text
    missing_observation: Text
    demote_if: Text
    rank: int | None = Field(default=None, ge=1, le=8, strict=True)
    status: Literal["active", "withdrawn"] = "active"

    @model_validator(mode="after")
    def distinct_sources(self) -> Self:
        if len(set(self.support)) != len(self.support) or len(set(self.counterevidence)) != len(
            self.counterevidence
        ):
            raise ValueError("Cite a source once per side")
        return self


def validate_ranking(hypotheses: list[Hypothesis]) -> None:
    if len({h.key.casefold() for h in hypotheses}) != len(hypotheses):
        raise ValueError("Each explanation requires a distinct stable key")
    if not any(h.support or h.counterevidence for h in hypotheses):
        raise ValueError("Ground the comparison in at least one recorded source")
    active = [h for h in hypotheses if h.status == "active"]
    ranks = [h.rank or i for i, h in enumerate(active, start=1)]
    previous = 0
    for position, rank in enumerate(ranks, start=1):
        if rank not in (previous, previous + 1, position):
            raise ValueError("Start at rank one; keep ties together and order the remaining ranks")
        previous = rank


class HypothesisEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    question: Text
    cutoff: EventID
    decision_revision: EventID | None = None
    suggestion_call_id: EventID | None = None
    prior_revision: EventID | None = None
    hypotheses: list[Hypothesis] = Field(min_length=2, max_length=8)
    reason: Text
    next_observation: Text
    revealed: References = Field(default_factory=list)
    stop_reason: StopReason | None = None
    max_rounds: int = Field(default=3, ge=1, le=12, strict=True)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        validate_ranking(self.hypotheses)
        if len(set(self.revealed)) != len(self.revealed):
            raise ValueError("Only reveal an observation once")
        return self

    def cited(self) -> set[str]:
        return {ref for h in self.hypotheses for ref in (*h.support, *h.counterevidence)}
