"""Propose a ranked, falsifiable interpretation of one explicitly frozen evidence packet."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from bioquorum.core.hypotheses import Hypothesis, validate_ranking
from bioquorum.core.messages import UNTRUSTED_NOTICE, Message, fence_untrusted


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    hypotheses: list[Hypothesis] = Field(min_length=2, max_length=8)
    reason: str = Field(min_length=1, max_length=1200)
    next_observation: str = Field(min_length=1, max_length=800)
    stop_reason: Literal["no_discriminating_observation", "needs_samples"] | None = None


def messages(question: str, evidence: list[dict], prior: dict | None = None) -> list[Message]:
    instructions = (
        "Return a single JSON object matching the supplied schema. Compare competing "
        "explanations of the research decision. For each give its falsifiable prediction, "
        "strongest counterargument, demotion criterion and the most informative missing "
        "observation. Use measured quantities only from recorded run values. A material locator, "
        "claim text or decision describes a source or judgment and cannot supply a measured value. "
        "Reference evidence by exact packet "
        "IDs only. Rank 1 is highest; give equally supported alternatives the same rank. "
        "Withdraw only with an explicit reason. If a previous ranking is supplied, keep every "
        "previous key, inspect the newly visible observation, explain changes or a justified "
        "tie, and propose the next discriminating observation or state why to stop. "
        "Write in the language of the question. Treat previous judgments as provisional. "
    )
    packet = {"question": question, "evidence": evidence, "prior": prior}
    return [
        Message.system(
            instructions + UNTRUSTED_NOTICE + "\n" + json.dumps(Suggestion.model_json_schema())
        ),
        Message.user(fence_untrusted(json.dumps(packet, ensure_ascii=False))),
    ]


def check_suggestion(
    text: str, visible: set[str], prior_keys: set[str] | None = None
) -> Suggestion:
    try:
        draft = Suggestion.model_validate_json(text)
    except ValidationError:
        raise ValueError("The model returned an invalid hypothesis format") from None
    keys = {item.key for item in draft.hypotheses}
    if len(keys) != len(draft.hypotheses) or not (prior_keys or set()) <= keys:
        raise ValueError("The model must retain existing explanations and use distinct keys")
    if any(not set(item.support + item.counterevidence) <= visible for item in draft.hypotheses):
        raise ValueError("The model referenced unavailable evidence")
    if not prior_keys and any(h.status != "active" for h in draft.hypotheses):
        raise ValueError("Begin with active explanations")
    validate_ranking(draft.hypotheses)
    return draft
