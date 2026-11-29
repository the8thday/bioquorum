"""What a review is judged against (ARCHITECTURE.md §6.5).

Checks see only :class:`Evidence` and :class:`ClaimInput`, never storage or models, so the
same checks run on a live session (``from_events``) and on the injected-error corpus
(``from_case``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from bioquorum.core import events as ev
from bioquorum.core.coverage import coverage_view, public_record_body
from bioquorum.core.enums import Actor, ClaimKind, OutputStream
from bioquorum.core.messages import TextPart
from bioquorum.core.refs import NamedValue, QuoteRef
from bioquorum.tools.builtin.citation import CITATION_LOOKUP

KERNEL_TOOLS = frozenset({"python_execute", "r_execute"})
"""Their output is not a quotable source: text the kernel prints is not evidence (ADR-014)."""


@dataclass(frozen=True)
class RunEvidence:
    run_id: str
    succeeded: bool
    code: str
    stdout: str


@dataclass(frozen=True)
class CitationEvidence:
    key: str  # what answers cite: "c1" in the corpus, "PMID:123" / "DOI:10.x/y" live
    title: str = ""
    abstract: str = ""
    doi: str | None = None
    pmid: str | None = None

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.abstract}"


@dataclass(frozen=True)
class PlanStep:
    text: str
    done: bool | None = None  # None: unknown, infer from runs and the answer


@dataclass(frozen=True)
class DeclaredValue:
    """A ``bq.value`` declaration and the run that made it (ADR-014)."""

    value: NamedValue
    run_id: str


@dataclass(frozen=True)
class Source:
    """A tool result that quotes may come from, with its alias (``s1``, ``s2`` ...)."""

    alias: str
    call_id: str
    tool: str
    text: str
    excerpt: str | None = None
    source_event_id: str | None = None
    task_id: str | None = None


def result_text(part) -> str:
    return "\n".join(c.text for c in part.content if isinstance(c, TextPart))


NON_SOURCE_TOOLS = {
    *KERNEL_TOOLS,
    "ask_clarification",
    "research_coverage",
    "record_plan_step",
    "request_plan_deviation",
    "replay_recorded_run",
    "stage_blind_inputs",
    "plan_comparison",
    "compare_method_arm",
    "export_research_bundle",
    "open_skill",
    "read_program_context",
    "read_project_note",
    "draft_project_note",
    "save_project_note",
    "register_upload",
    "delegate_literature",
    "delegate_tasks",
    "stage_tool_source",
}


def is_source(p: ev.ToolCallFinished) -> bool:
    return (
        p.tool not in NON_SOURCE_TOOLS and p.tool != CITATION_LOOKUP.name and not p.result.is_error
    )


def _sources(event: ev.EventPayload) -> Iterator[Source]:
    if isinstance(event, ev.ToolCallFinished) and is_source(event):
        yield Source("", event.call_id, event.tool, result_text(event.result))
    elif isinstance(event, ev.LiteratureFinished) and event.outcome == "completed":
        for excerpt in event.sources:
            header = f"{excerpt.identifier}\n" if excerpt.identifier else ""
            yield Source(
                "",
                excerpt.call_id,
                excerpt.tool,
                header + excerpt.text,
                excerpt.text,
                excerpt.source_event_id,
                event.task_id,
            )


def source_aliases(events: Iterable[ev.Event]) -> dict[str, str]:
    """Assign stable source aliases for direct tool results and approved excerpts."""
    out: dict[str, str] = {}
    for event in events:
        if event.type not in (
            ev.ToolCallFinished.event_type,
            ev.LiteratureFinished.event_type,
            ev.SubtaskFinished.event_type,
        ):
            continue
        for source in _sources(event.parsed()):
            if source.call_id not in out:
                out[source.call_id] = f"s{len(out) + 1}"
    return out


@dataclass
class Evidence:
    question: str = ""
    runs: list[RunEvidence] = field(default_factory=list)
    citations: list[CitationEvidence] = field(default_factory=list)
    plan: list[PlanStep] = field(default_factory=list)
    answer: str = ""
    values: dict[str, DeclaredValue] = field(default_factory=dict)
    """Named values of successful runs; for a repeated name, the latest declaration."""
    sources: list[Source] = field(default_factory=list)

    coverage: dict[str, Any] | None = None

    def run(self, run_id: str) -> RunEvidence | None:
        return next((r for r in self.runs if r.run_id == run_id), None)

    def citation(self, key: str) -> CitationEvidence | None:
        k = normalise_key(key)
        return next((c for c in self.citations if normalise_key(c.key) == k), None)

    # ------------------------------------------------------------- builders

    @classmethod
    def from_case(cls, case: dict[str, Any]) -> Evidence:
        e = case.get("evidence") or {}
        return cls(
            coverage=e.get("coverage"),
            question=case.get("question", ""),
            runs=[
                RunEvidence(
                    run_id=r["run_id"],
                    succeeded=r.get("status") == "succeeded",
                    code=r.get("code", ""),
                    stdout=r.get("stdout", ""),
                )
                for r in e.get("runs") or []
            ],
            citations=[
                CitationEvidence(
                    key=c["key"],
                    title=c.get("title", ""),
                    abstract=c.get("abstract", ""),
                    doi=c.get("doi"),
                    pmid=str(c["pmid"]) if c.get("pmid") else None,
                )
                for c in e.get("citations") or []
            ],
            plan=[PlanStep(text=s) for s in e.get("plan") or []],
            answer=case.get("answer", ""),
        )

    @classmethod
    def from_events(cls, events: Iterable[ev.Event], *, answer: str = "") -> Evidence:
        """Runs from run_* events; citations from identifiers seen in tool results; plan
        steps from plan_* events; named values from run_finished; quotable sources from
        non-kernel tool results."""
        events = list(events)
        builder = EvidenceBuilder()
        for event in events:
            builder.observe(event, event.parsed())
        return builder.view(coverage_view(events), answer=answer)


class EvidenceBuilder:
    """Accumulate one ordered prefix for point-in-time answer rendering."""

    def __init__(self) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.values: dict[str, DeclaredValue] = {}
        self.sources: list[Source] = []
        self.citations: dict[str, CitationEvidence] = {}
        self.source_ids: set[str] = set()
        self.plan: ev.PlanProposed | None = None
        self.plan_approved = False
        self.done: set[int] = set()
        self.question = ""
        self.languages: dict[str, str] = {}
        self.name_languages: dict[str, set[str]] = {}

    def observe(self, event: ev.Event, payload: ev.EventPayload) -> None:
        p = payload
        if isinstance(p, ev.UserMessage):
            self.question = self.question or p.message.text()
            if event.actor is Actor.USER:
                self.name_languages.clear()
        elif isinstance(p, ev.RunStarted) and not p.verification_run:
            self.languages[p.run_id] = p.language
            self.runs[p.run_id] = {"code": p.code, "stdout": [], "ok": False}
        elif isinstance(p, ev.RunOutput) and p.run_id in self.runs and p.text:
            fragments = self.runs[p.run_id]["stdout"]
            if p.stream is OutputStream.DISPLAY:
                if fragments and not fragments[-1].endswith("\n"):
                    fragments.append("\n")
                fragments.append(p.text.rstrip("\n") + "\n")
            else:
                fragments.append(p.text)
        elif isinstance(p, ev.RunFinished) and p.run_id in self.runs:
            self.runs[p.run_id]["ok"] = True
            for nv in p.values:
                self.values.pop(nv.name, None)
                owners = self.name_languages.setdefault(nv.name, set())
                owners.add(self.languages[p.run_id])
                if len(owners) == 1:
                    self.values[nv.name] = DeclaredValue(nv, p.run_id)
        elif isinstance(p, ev.ToolCallFinished | ev.LiteratureFinished):
            for source in _sources(p):
                if source.call_id in self.source_ids:
                    continue
                self.source_ids.add(source.call_id)
                self.sources.append(replace(source, alias=f"s{len(self.sources) + 1}"))
                for citation in citations_in_text(source.text):
                    self.citations[citation.key] = _richer(
                        self.citations.get(citation.key), citation
                    )
        elif isinstance(p, ev.TurnRequested | ev.SessionForked) or (
            isinstance(p, ev.TurnFinished) and p.outcome != "interrupted"
        ):
            self.plan = None
            self.plan_approved = False
            self.done.clear()
        elif isinstance(p, ev.PlanProposed):
            self.plan = p
            self.plan_approved = False
            self.done.clear()
        elif (
            isinstance(p, ev.PlanApproved | ev.PlanAbandoned | ev.PlanStepDone)
            and self.plan
            and self.plan.plan_id == p.plan_id
        ):
            if isinstance(p, ev.PlanStepDone):
                if self.plan_approved:
                    self.done.add(p.step_index)
            else:
                self.plan_approved = isinstance(p, ev.PlanApproved)

    def view(self, coverage: dict | None, *, answer: str = "") -> Evidence:
        return Evidence(
            coverage=coverage,
            question=self.question,
            answer=answer,
            runs=[
                RunEvidence(rid, r["ok"], r["code"], "".join(r["stdout"]))
                for rid, r in self.runs.items()
            ],
            citations=list(self.citations.values()),
            sources=list(self.sources),
            values=dict(self.values),
            plan=[
                PlanStep(text=text, done=(i in self.done) or None)
                for i, text in enumerate(self.plan.steps)
            ]
            if self.plan and self.plan_approved
            else [],
        )


@dataclass(frozen=True)
class ClaimInput:
    index: int
    text: str
    kind: ClaimKind
    claim_id: str | None = None
    run_refs: tuple[str, ...] = ()
    """Runs the claim explicitly relies on (Claim refs, or "run r2" in its text)."""
    quote_refs: tuple[QuoteRef, ...] = ()
    """Resolved and checked quote bindings supplied by the review service."""

    def all_run_refs(self) -> tuple[str, ...]:
        named = re.findall(r"\b[Rr]un\s+([A-Za-z0-9]+)\b", self.text)
        refs = [
            *self.run_refs,
            *(n for n in named if re.fullmatch(r"r\d+|[0-9A-HJKMNP-TV-Z]{26}", n)),
        ]
        return tuple(dict.fromkeys(refs))


# ----------------------------------------------------------------- citation identifiers

_PMID = re.compile(r"\bPMID[:\s]*([0-9]{5,9})\b", re.I)
_DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\]\)>,;\"']+)", re.I)
_KEY = re.compile(r"\[([^\[\]]+)\]")


def normalise_key(key: str) -> str:
    k = key.strip()
    m = _PMID.fullmatch(k) or re.fullmatch(r"(?i)pmid[:\s]*(\d+)", k)
    if m:
        return f"PMID:{m.group(1)}"
    if k.lower().startswith("doi:"):
        k = k[4:]
    if _DOI.fullmatch(k):
        return f"DOI:{k.rstrip('.').lower()}"
    return k.lower()


def citation_spans(text: str) -> Iterator[tuple[int, int, str]]:
    """The exact citation tokens within brackets, excluding surrounding quantitative text."""
    for group in _KEY.finditer(text):
        for token in re.finditer(r"[^;,]+", group[1]):
            key = token[0].strip()
            if (
                re.fullmatch(r"c\d+", key)
                or _PMID.fullmatch(key)
                or key.lower().startswith(("doi:", "pmid"))
            ):
                yield group.start(1) + token.start(), group.start(1) + token.end(), key


def cited_keys(text: str) -> list[str]:
    """Keys an answer cites: [c1], [c1, c2], [PMID:123], [DOI:10.x/y]."""
    return [key for _, _, key in citation_spans(text)]


_JSON_PMID = re.compile(r'"pmid"\s*:\s*"?(\d{5,9})"?', re.I)
_JSON_DOI = re.compile(r'"doi"\s*:\s*"(10\.\d{4,9}/[^"]+)"', re.I)
_JSON_TITLE = re.compile(r'"title"\s*:\s*"([^"]{5,400})"')
_MAX_BODY = 6000


def _richer(old: CitationEvidence | None, new: CitationEvidence) -> CitationEvidence:
    """Keep the most informative record per identifier: a full record beats a search-list
    line; two full records (e.g. summary + full text) are merged."""
    if old is None:
        return new
    if bool(new.title) != bool(old.title):
        return new if new.title else old
    if not new.title:  # two list lines: keep the longer
        return new if len(new.abstract) > len(old.abstract) else old
    if new.abstract in old.abstract:
        return old
    merged = f"{old.abstract}\n\n{new.abstract}"[:_MAX_BODY]
    return CitationEvidence(old.key, old.title, merged, old.doi or new.doi, old.pmid or new.pmid)


def source_documents(text: str) -> list[str]:
    """Recognize flat record lists and explicitly PMID-headed text records."""
    body = public_record_body(text)
    try:
        data = json.loads(body)
    except ValueError:
        blocks = re.split(r"\n\s*\n(?=PMID:\s*\d+\s*\n)", text, flags=re.I)
        if len(blocks) > 1 and re.match(r"^PMID:\s*\d+\s*\n", blocks[0], re.I):
            return blocks
        return [text]
    if isinstance(data, dict):
        for key in ("articles", "papers", "results", "records", "studies"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if isinstance(data, list) and all(isinstance(item, dict) for item in data):
        # Public adapters emit compact canonical JSON. Keep raw JSON field quotes bindable.
        separators = (",", ":") if body != text else None
        return [json.dumps(item, ensure_ascii=False, separators=separators) for item in data]
    return [text]


def citations_in_text(text: str) -> list[CitationEvidence]:
    return [citation for doc in source_documents(text) for citation in _document_citations(doc)]


def _document_citations(text: str) -> list[CitationEvidence]:
    """Literature records in a tool result.

    One record (a single PMID, as from ``get article``): title + the text as context, keyed
    by PMID and DOI. Several (a search list): one entry per identifier whose context is only
    the line it appears on, so one paper's abstract is never another paper's evidence."""
    pmids = list(dict.fromkeys([*_PMID.findall(text), *_JSON_PMID.findall(text)]))
    dois = list(
        dict.fromkeys(d.rstrip(".") for d in [*_DOI.findall(text), *_JSON_DOI.findall(text)])
    )
    if len(pmids) == 1 and len(dois) <= 1:
        pmid, doi = pmids[0], (dois[0] if dois else None)
        title = next(
            (ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), ""
        )
        if not title:
            m = _JSON_TITLE.search(text)
            title = m.group(1) if m else ""
        body = text[:_MAX_BODY]
        found = [CitationEvidence(f"PMID:{pmid}", title, body, doi, pmid)]
        if doi:
            found.append(CitationEvidence(f"DOI:{doi.lower()}", title, body, doi, pmid))
        return found
    lines = text.splitlines()

    def line_of(ident: str) -> str:
        for line in lines:
            if ident in line and not any(
                other in line for other in (*pmids, *dois) if other != ident
            ):
                return line.strip()[:500]
        return ""

    found = [CitationEvidence(f"PMID:{p}", "", line_of(p), None, p) for p in pmids]
    found += [CitationEvidence(f"DOI:{d.lower()}", "", line_of(d), d, None) for d in dois]
    return found
