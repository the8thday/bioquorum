# Frozen local antibody checks

Run `uv run --no-sync python evals/v1_6_antibody.py` from the repository root.
The script verifies both SHA-256 manifests, calls the tool through an isolated
event store and scores the recorded model answers without contacting a provider.
See the [acceptance record](../../../docs/release/v1.6-acceptance.md#antibody-checks).

## Eight development cases

The input, prompt and expected response were frozen before implementing the
checker. Cases a–f use the variable domains of chains B and A in the repository
[1N8Z snapshot](../../../examples/v11/data/1N8Z.fasta). The extended loop in d
and the discrepant source for c are synthetic. Records include a matching
declaration, conflicting schemes, EU, absent metadata, a different chain and
case/space differences. Cases g and h are short synthetic sequences with
overlapping hits and a proline exclusion. The expected offsets were checked
with the offline numbering tools below and the motif positions by inspection.
The small set repeats sequences between definitions and is suitable for regression.

The first blind session received only `prompt.txt` and `cases.json`. Its one
response is in `model-output.json`. Each CDR token includes the chain, CDR index
and both endpoints. Each site token includes the chain and starting residue
within a risk class. A duplicate adds a false positive. A wrong start or end is
one missed reference and one extra prediction. Numbering and source agreement
are exact status comparisons including unavailable cases.

## Additional public CDR panel

The panel contains the deposited sequences of two antibody polymer entities
per entry. Entity identifiers are preserved. Other proteins in a complex are
excluded. Each source was the RCSB FASTA entry at
`https://www.rcsb.org/fasta/entry/ID/display` on 2026-12-12.

- Development uses [4NYL](https://www.rcsb.org/structure/4NYL),
  [5GGR](https://www.rcsb.org/structure/5GGR) and
  [5JXE](https://www.rcsb.org/structure/5JXE). This split was used to revise
  framework matching and the supported heavy-chain loop length.
- Held-out uses [5X8L](https://www.rcsb.org/structure/5X8L),
  [5X8M](https://www.rcsb.org/structure/5X8M),
  [3EOA](https://www.rcsb.org/structure/3EOA) and
  [1VGE](https://www.rcsb.org/structure/1VGE). A fresh blind session saw only
  `panel/blind.txt`. Its response is in `panel/model.json`. No template adjustment
  followed the held-out evaluation.

Both blind sessions used the host Codex model (GPT-6.3 Astra) once each.
They were instructed to answer by inspection. File input and archival were
separate from scoring. Neither had the reference answers or the other session's
response. This is an offline replay of recorded answers, with no API cost estimate.

The original reference uses [AbNumber](https://abnumber.readthedocs.io/en/latest/)
0.4.4 with ANARCI 2026.2.13.2. The secondary held-out reference in
`panel/anarcii.json` was obtained after a discrepancy using ANARCII 2.0.8 on CPU.
These are local reference tools only. They are not runtime or CI dependencies.
To reproduce the reference in a separate environment that already has those
packages, use the following on each entity's full sequence for each scheme.

```python
from abnumber import Chain


def ranges(sequence, scheme, secondary=False):
    options = {"use_anarcii": True, "anarcii_args": {"cpu": True, "ncpu": 1}} if secondary else {}
    chain = Chain(sequence, scheme=scheme.lower(), **options)
    start = sequence.index(chain.seq) + 1
    positions = [(i, p.get_region()) for i, (p, _) in enumerate(chain, start)]
    return [
        [min(ids), max(ids)]
        for region in ("CDR1", "CDR2", "CDR3")
        if (ids := [i for i, name in positions if name == region])
    ]
```

Panel scoring assigns each chain × scheme × CDR one of exact, different or
unassigned. All three outcomes stay in the denominator. The secondary run
does not replace the primary reference. Agreement with either tool alone
cannot establish the biological correctness of a disputed boundary.
