"""Local sequence flags and record comparison, independent of scientific evidence grades."""

import json
from collections import Counter
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bioquorum.core.candidates import Label, normalize_regions
from bioquorum.core.enums import PermissionClass
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.tools.antibody_numbering import STANDARD, annotate, locate
from bioquorum.tools.context import ToolContext
from bioquorum.tools.spec import ToolResult, ToolSpec

RULESET = "variable-domain-1"
Scheme = Literal["IMGT", "Kabat", "Chothia"]
_MAX_SITES = 2000
_SITE_TYPES = ("deamidation", "isomerization", "oxidation", "n_glycosylation", "unpaired_cysteine")


class _Record(BaseModel):
    """A second account of the same construct, with the same chain identifiers."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    source: Label
    chains: dict[str, str] = Field(min_length=1, max_length=32)
    scheme: Literal["IMGT", "Kabat", "Chothia", "EU"] | None = None


class SequenceInput(BaseModel):
    """MCP takes caller-provided sequences only, never project record identifiers."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    chains: dict[str, str] = Field(
        min_length=1, max_length=32, description="Amino acids by chain name, no gaps."
    )
    variable_regions: dict[str, str] = Field(
        default_factory=dict,
        max_length=32,
        description="Optionally declare complete V domains as unique substrings.",
    )
    scheme: Scheme
    records: list[_Record] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def validate_records(self) -> Self:
        payload = self.model_dump(mode="json")
        if len(json.dumps(payload)) > 1_000_000:
            raise ValueError("Supply at most 1 MB of sequence records")
        check_recordable_json(payload)
        for raw in (self.chains, self.variable_regions, *(r.chains for r in self.records)):
            if any(not seq.isascii() for seq in raw.values()):
                raise ValueError("Use ASCII amino acid codes")
            normalize_regions(raw)
        return self


def _status(status: str, detail: str) -> dict:
    return {"status": status, "detail": detail}


def _numbering(scheme: str, records: list[dict]) -> dict:
    declared = [r.get("scheme") for r in records]
    known = {s for s in declared if s and s != "unknown"}
    if not known:
        return _status("not_checked", "No recognized numbering declaration in the source records.")
    if known != {scheme}:
        return _status(
            "flagged",
            f"Selected {scheme}. Source declarations: {', '.join(sorted(known))}. Do not mix coordinates.",
        )
    if not all(s == scheme for s in declared) or any(
        r.get("incomplete_numbering") for r in records
    ):
        return _status(
            "partial",
            f"Only some source chains declare {scheme}. Other declarations are missing or unknown.",
        )
    return _status(
        "checked", f"All supplied record declarations name {scheme}. This checks labels only."
    )


def _compare(chains: dict[str, str], record: dict) -> dict:
    other = normalize_regions(record["chains"])
    unresolved = not chains or chains.keys() != other.keys()
    differences = []
    for name, seq in chains.items():
        if name not in other:
            continue
        ref = other[name]
        if len(ref) != len(seq):
            differences.append(f"{name} length {len(seq)} vs {len(ref)}")
            continue
        for i, (a, b) in enumerate(zip(seq, ref, strict=True), 1):
            if a not in STANDARD or b not in STANDARD:
                unresolved = True
            elif a != b:
                differences.append(f"{name} position {i}: {a} vs {b}")
                break
    if differences:
        info = _status(
            "mismatch",
            "First difference per conflicting chain (construct vs source): "
            + ", ".join(differences),
        )
    elif unresolved:
        info = _status("not_checked", "Incomplete chain correspondence or ambiguous residues.")
    else:
        info = _status("match", "All named chain sequences match.")
    return {"source": record["source"], "scheme": record.get("scheme"), **info}


def _consistency(comparisons: list[dict]) -> dict:
    counts = Counter(row["status"] for row in comparisons)
    if counts["mismatch"]:
        return _status(
            "flagged", f"{counts['mismatch']} conflicting record(s). Review the original sources."
        )
    if not counts["match"]:
        return _status("not_checked", "No complete record for comparison.")
    if counts["not_checked"]:
        return _status("partial", "Only some records could be compared.")
    return _status("checked", f"Full sequence match in {len(comparisons)} record(s).")


def _motifs(seq: str, index: int, extra_cys: bool):
    aa = seq[index]
    pair = seq[index : index + 2]
    if aa == "N":
        if pair in ("NG", "NS"):
            yield "deamidation", pair
        if (
            index + 2 < len(seq)
            and seq[index + 1] in STANDARD
            and seq[index + 1] != "P"
            and seq[index + 2] in "ST"
        ):
            yield "n_glycosylation", seq[index : index + 3]
    elif pair in ("DD", "DG", "DH", "DS", "DT"):
        yield "isomerization", pair
    elif aa in "MW":
        yield "oxidation", aa
    elif aa == "C" and extra_cys:
        yield "unpaired_cysteine", aa


def check_sequences(
    *, chains: dict[str, str], variable_regions: dict[str, str], scheme: str, records: list[dict]
) -> dict:
    """Compute a transient report. Offsets refer to the normalized full chains."""
    if scheme not in ("IMGT", "Kabat", "Chothia"):
        raise ValueError("Choose IMGT, Kabat or Chothia for variable-domain CDRs")
    chains = normalize_regions(chains)
    regions = normalize_regions(variable_regions)
    domains, requested = locate(chains, regions)
    reports = []
    maps: dict[str, dict[int, tuple[str, str]]] = {name: {} for name in chains}
    anchors = set()
    for domain in domains:
        report, positions = annotate(domain, scheme)
        reports.append(report)
        maps[domain.chain].update(positions)
        # Both conserved cysteines are required by the framework template.
        anchors.add((domain.chain, domain.start + (21 if domain.kind == "H" else 22)))
        anchors.add(
            (domain.chain, domain.end - (11 if domain.kind == "H" else 10) - domain.lengths[2])
        )
    if not domains:
        cdr = _status(
            "not_checked", "No unique complete V domain fits the supported framework templates."
        )
    else:
        coverage = "checked" if len(domains) == requested and all(maps.values()) else "partial"
        scope = "declared V regions" if regions else "chain starts"
        cdr = _status(
            coverage,
            f"{len(domains)}/{requested} {scope} mapped on {sum(map(bool, maps.values()))}/{len(chains)} chains. "
            "Estimated boundaries. Confirm unusual frameworks independently.",
        )

    sites = []
    counts: Counter[str] = Counter()
    ambiguous = 0
    residues = 0
    for name, seq in chains.items():
        for pos, aa in enumerate(seq, 1):
            residues += 1
            ambiguous += int(aa not in STANDARD)
            label, region = maps[name].get(pos, (None, "Unmapped"))
            extra = label is not None and (name, pos) not in anchors
            for kind, motif in _motifs(seq, pos - 1, extra):
                counts[kind] += 1
                if len(sites) < _MAX_SITES:
                    sites.append(
                        dict(
                            chain=name,
                            position=pos,
                            kind=kind,
                            motif=motif,
                            region=region,
                            label=label,
                        )
                    )
    total = counts.total()
    mapped = sum(len(m) for m in maps.values())
    site_checks = {}
    for kind in _SITE_TYPES:
        covered = mapped if kind == "unpaired_cysteine" else residues - ambiguous
        if not covered:
            status = "not_checked"
        elif covered < residues:
            status = "partial"
        else:
            status = "flagged" if counts[kind] else "checked"
        site_checks[kind] = {"status": status, "count": counts[kind] if covered else None}
    detail = (
        f"{total} motif flag(s). Sequence patterns alone cannot establish modification or free thiols. "
        f"Extra cysteines screened only in mapped V domains ({mapped}/{residues} residues)."
    )
    if ambiguous:
        detail += f" {ambiguous} ambiguous residue(s) excluded."
    if total > len(sites):
        detail += f" Only the first {len(sites)} flags are listed."
    if residues == ambiguous:
        flags = _status("not_checked", "No standard amino acid sequence.")
    elif mapped < residues or ambiguous or total > len(sites):
        flags = _status("partial", detail)
    else:
        flags = _status("flagged" if sites else "checked", detail)
    comparisons = [_compare(chains, r) for r in records]
    return dict(
        ruleset=RULESET,
        scheme=scheme,
        domains=reports,
        sites=sites,
        site_checks=site_checks,
        comparisons=comparisons,
        checks=dict(
            numbering=_numbering(scheme, records),
            cdr=cdr,
            sites=flags,
            consistency=_consistency(comparisons),
        ),
    )


async def _run(args: SequenceInput, ctx: ToolContext) -> ToolResult:
    return ToolResult.text(json.dumps(check_sequences(**args.model_dump())))


CHECK_SEQUENCES = ToolSpec(
    "check_antibody_sequences",
    "Screen supplied protein chains for variable-domain CDRs, sequence motifs and inconsistent records. "
    "Use one scheme per call. Results are estimates, not experimental evidence. Inputs are audited locally.",
    _run,
    PermissionClass.EXECUTE,
    args_model=SequenceInput,
)
