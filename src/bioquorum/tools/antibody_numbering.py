"""Conservative V-domain templates. All external coordinates are 1-based and inclusive.

Align framework landmarks first. Only the supported loop lengths may vary. Never
apply scheme boundaries directly to raw chain offsets or guess a missing anchor.
"""

import re
from dataclasses import dataclass
from string import ascii_uppercase

STANDARD = frozenset("ACDEFGHIKLMNPQRSTVWY")
# Boundaries in the selected numbering system, including insertions at each base.
_BOUNDS = {
    "IMGT": {"H": ((27, 38), (56, 65), (105, 117)), "L": ((27, 38), (56, 65), (105, 117))},
    "Kabat": {"H": ((31, 35), (50, 65), (95, 102)), "L": ((24, 34), (50, 56), (89, 97))},
    "Chothia": {"H": ((26, 32), (52, 56), (95, 102)), "L": ((24, 34), (50, 56), (89, 97))},
}


@dataclass(frozen=True)
class Domain:
    chain: str
    start: int
    kind: str
    sequence: str
    # Linear lengths of the three loops under the IMGT definition.
    lengths: tuple[int, int, int]

    @property
    def end(self) -> int:
        return self.start + len(self.sequence) - 1


def _fit(chain: str, start: int, seq: str, *, exact: bool) -> list[Domain]:
    """Require the two conserved cysteines, FR2 W, a supported FR3 and FR4.

    A chain may continue into a constant region. A declared V region must
    match end to end. Enumerate possible placements to detect ambiguous fits.
    """
    matches = []
    for kind in ("H", "L"):
        heavy = kind == "H"
        first = 21 if heavy else 22
        if seq[first : first + 1] != "C":
            continue
        for n1 in range(8, 11) if heavy else range(6, 13):
            w = first + 6 + n1  # FR2 tryptophan, IMGT position 41
            if not re.match(r"W[VI][RKQ]" if heavy else r"W[YFL][QHK]", seq[w : w + 3]):
                continue
            if heavy and seq[w + 11 : w + 12] != "W":
                continue
            for n2 in (7, 8, 9, 10) if heavy else (3,):
                c = w + (52 if heavy else 50) + n2
                if not re.fullmatch("[YFH][YF]C", seq[c - 2 : c + 1]):
                    continue
                # H3 retains two residues before Kabat H95 and two at H101-102.
                # Anchor on the conserved C and J motif even for short loops.
                for n3 in range(6, 31) if heavy else range(8, 15):
                    j = c + 1 + n3
                    end = j + (11 if heavy else 10)
                    if end > len(seq) or (exact and end != len(seq)):
                        continue
                    tail = r"WG.G..V.V.." if heavy else r"FG.G....[ILV]."
                    if not re.fullmatch(tail, seq[j:end]) or set(seq[:end]) - STANDARD:
                        continue
                    matches.append(Domain(chain, start, kind, seq[:end], (n1, n2, n3)))
    return matches


def locate(chains: dict[str, str], regions: dict[str, str]) -> tuple[list[Domain], int]:
    """Use explicit, unique region placements when supplied, otherwise chain starts."""
    windows = []
    if regions:
        for region in regions.values():
            offsets = [(name, seq.find(region)) for name, seq in chains.items() if region in seq]
            if not offsets:
                raise ValueError("A declared variable region is absent from all chains")
            if len(offsets) != 1:
                continue
            name, index = offsets[0]
            if chains[name].find(region, index + 1) == -1:
                windows.append((name, index + 1, region))
    else:
        windows = [(name, 1, seq) for name, seq in chains.items()]
    found = []
    for name, start, seq in sorted(windows):
        fits = _fit(name, start, seq, exact=bool(regions))
        if len(fits) == 1:
            found.append(fits[0])
    # Overlapping declarations are ambiguous even if each has a unique placement.
    unique = [
        a
        for a in found
        if not any(
            a is not b and a.chain == b.chain and b.start <= a.end and a.start <= b.end
            for b in found
        )
    ]
    return unique, len(regions or chains)


def _span(first: int, last: int) -> list[str]:
    return [str(i) for i in range(first, last + 1)]


def _insert(position: int, n: int) -> list[str]:
    return [f"{position}{letter}" for letter in ascii_uppercase[:n]]


def _imgt_loop(first: int, last: int, n: int) -> list[str]:
    """Short loops leave a central gap. Long CDR3 expands between 111 and 112."""
    excess = n - (last - first + 1)
    if excess <= 0:
        return _span(first, first + (n - 1) // 2) + _span(last - n // 2 + 1, last)
    return (
        _span(105, 111)
        + _insert(111, excess // 2)
        + _insert(112, (excess + 1) // 2)[::-1]
        + _span(112, 117)
    )


def _third(first: int, anchor: int, n: int) -> list[str]:
    """Kabat and Chothia CDR3 insertions precede the last two residues."""
    split = first + n - 3
    return (
        _span(first, min(anchor, split))
        + _insert(anchor, max(0, split - anchor))
        + _span(anchor + 1, anchor + 2)
    )


def _labels(domain: Domain, scheme: str) -> list[str]:
    n1, n2, n3 = domain.lengths
    heavy = domain.kind == "H"
    if scheme == "IMGT":
        fr1 = _span(1, 9) + _span(11, 26) if heavy else _span(1, 26)
        fr3 = _span(66, 72) + _span(74, 80) + _span(81 if heavy else 83, 104)
        return (
            fr1
            + _imgt_loop(27, 38, n1)
            + _span(39, 55)
            + _imgt_loop(56, 65, n2)
            + fr3
            + _imgt_loop(105, 117, n3)
            + _span(118, 128 if heavy else 127)
        )
    if heavy:
        ins = 35 if scheme == "Kabat" else 31
        return (
            _span(1, ins)
            + _insert(ins, n1 - 8)
            + _span(ins + 1, 52)
            + _insert(52, n2 - 7)
            + _span(53, 82)
            + _insert(82, 3)
            + _span(83, 94)
            + _third(95, 100, n3 - 2)
            + _span(103, 113)
        )
    ins = 27 if scheme == "Kabat" else 30
    return (
        _span(1, ins)
        + _insert(ins, n1 - 6)
        + _span(ins + 1, 88)
        + _third(89, 95, n3)
        + _span(98, 107)
    )


def annotate(domain: Domain, scheme: str) -> tuple[dict, dict[int, tuple[str, str]]]:
    """Derive both reported CDR strings and site annotations from one position map."""
    bounds = _BOUNDS[scheme][domain.kind]
    positions = {}
    for offset, (label, _) in enumerate(zip(_labels(domain, scheme), domain.sequence, strict=True)):
        number = int(label.rstrip(ascii_uppercase))
        region = next(
            (f"CDR{i}" for i, (a, b) in enumerate(bounds, 1) if a <= number <= b), "Framework"
        )
        positions[domain.start + offset] = (domain.kind + label, region)
    loops = []
    for i in range(1, 4):
        name = f"CDR{i}"
        indices = [pos for pos, (_, region) in positions.items() if region == name]
        a, b = indices[0], indices[-1]
        loops.append(
            dict(
                name=name,
                start=a,
                end=b,
                sequence=domain.sequence[a - domain.start : b - domain.start + 1],
                first=positions[a][0],
                last=positions[b][0],
            )
        )
    report = dict(
        chain=domain.chain,
        kind=domain.kind,
        start=domain.start,
        end=domain.end,
        method="Conserved framework template (estimated)",
        cdrs=loops,
    )
    return report, positions
