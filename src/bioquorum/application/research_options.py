"""Validated agent switches for a research session."""

from dataclasses import dataclass, field
from typing import Any

from bioquorum.agent.budget import Budget


class WorkspaceError(Exception):
    """A project setting or workspace operation cannot be used."""


@dataclass(frozen=True)
class AgentOptions:
    """``[agent]`` switches (ADR-018): each mechanism can be turned off on its own."""

    binding: bool = True  # evidence-binding prompt and source labels (ADR-014)
    binding_retries: int = 0  # opt in to sending unresolved bindings back
    budget: Budget = field(default_factory=Budget)
    compact_at_bytes: int | None = None
    stream: bool = False
    show_cost: bool = True
    skills: bool = False
    program_context: bool = False
    project_notes: bool = False
    candidate_proposals: bool = False
    pdf_measurement_proposals: bool = False
    literature_subtasks: bool = False
    specialists: bool = False
    subtasks: bool = False
    subtask_parallelism: int = 2
    subtask_tools: tuple[str, ...] = ()
    literature_tools: tuple[str, ...] = ()
    source_to_kernel: bool = False
    references: bool = False
    evidence_skills: bool = False
    domain_skills: bool = False
    first_pass: bool = False
    hypothesis_assistance: bool = False
    coverage: bool = False
    vision: bool = False

    @property
    def allows_references(self) -> bool:
        return self.references or self.first_pass


def parse_options(cfg: dict[str, Any], profile_name: str) -> AgentOptions:
    for flag in (
        "skills",
        "program_context",
        "project_notes",
        "candidate_proposals",
        "pdf_measurement_proposals",
        "literature_subtasks",
        "specialists",
        "subtasks",
        "source_to_kernel",
        "evidence_skills",
        "domain_skills",
        "first_pass",
        "hypothesis_assistance",
        "coverage",
        "references",
        "vision",
    ):
        if type(cfg.get(flag, False)) is not bool:
            raise WorkspaceError(f"[agent] {flag} must be true or false")
    literature = cfg.get("literature_tools", [])
    if (
        not isinstance(literature, list)
        or len(literature) > 12
        or any(not isinstance(name, str) or not 1 <= len(name) <= 64 for name in literature)
    ):
        raise WorkspaceError("[agent] literature_tools must list up to twelve exact tool names")
    if cfg.get("literature_subtasks") and not literature:
        raise WorkspaceError(
            "[agent] literature_subtasks requires an explicit literature_tools allowlist"
        )
    tools = cfg.get("subtask_tools", [])
    parallelism = cfg.get("subtask_parallelism", 2)
    if (
        not isinstance(tools, list)
        or len(tools) > 32
        or any(not isinstance(name, str) or not 1 <= len(name) <= 64 for name in tools)
    ):
        raise WorkspaceError("[agent] subtask_tools must list exact tool names")
    if profile_name != "minimal" and cfg.get("subtasks") and not tools:
        raise WorkspaceError("[agent] subtasks requires an explicit subtask_tools allowlist")
    if type(parallelism) is not int or not 1 <= parallelism <= 8:
        raise WorkspaceError("[agent] subtask_parallelism must be between 1 and 8")
    retries = cfg.get("binding_retries", AgentOptions.binding_retries)
    if type(retries) is not int or not 0 <= retries <= 2:
        raise WorkspaceError("[agent] binding_retries must be 0, 1 or 2")
    threshold = cfg.get("compact_at_bytes")
    if threshold is not None and (type(threshold) is not int or threshold <= 0):
        raise WorkspaceError("[agent] compact_at_bytes must be a positive integer")
    try:
        budget = Budget(
            tokens=cfg.get("budget_tokens"),
            usd=cfg.get("budget_usd"),
            seconds=cfg.get("budget_seconds"),
        )
    except ValueError as exc:
        raise WorkspaceError(f"[agent] {exc}") from exc
    return AgentOptions(
        binding=bool(cfg.get("binding", True)),
        binding_retries=retries,
        budget=budget,
        compact_at_bytes=threshold,
        stream=bool(cfg.get("stream", False)),
        show_cost=bool(cfg.get("show_cost", True)),
        skills=cfg.get("skills", False),
        program_context=cfg.get("program_context", False),
        project_notes=cfg.get("project_notes", False),
        candidate_proposals=profile_name != "minimal" and cfg.get("candidate_proposals", False),
        pdf_measurement_proposals=profile_name != "minimal"
        and cfg.get("pdf_measurement_proposals", False),
        literature_subtasks=cfg.get("literature_subtasks", False),
        literature_tools=tuple(literature),
        specialists=profile_name != "minimal" and cfg.get("specialists", False),
        subtasks=profile_name != "minimal" and cfg.get("subtasks", False),
        subtask_tools=tuple(tools),
        subtask_parallelism=parallelism,
        source_to_kernel=cfg.get("source_to_kernel", False),
        evidence_skills=cfg.get("evidence_skills", False),
        domain_skills=profile_name != "minimal" and cfg.get("domain_skills", False),
        first_pass=cfg.get("first_pass", False),
        hypothesis_assistance=profile_name != "minimal" and cfg.get("hypothesis_assistance", False),
        coverage=cfg.get("coverage", False),
        references=cfg.get("references", False),
        vision=cfg.get("vision", False),
    )
