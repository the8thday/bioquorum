"""Numbering offsets, conservative abstentions and overlapping sequence flags."""

import json
from pathlib import Path

import pytest

from bioquorum.tools.antibody import check_sequences

DATA = Path(__file__).resolve().parents[3] / "evals/assets/v1.6-antibody"
CASES = json.loads((DATA / "cases.json").read_text())
H, L = (CASES[0]["chains"][key] for key in ("H", "L"))


def check(chains, scheme="IMGT", regions=None, records=None):
    return check_sequences(
        chains=chains, variable_regions=regions or {}, scheme=scheme, records=records or []
    )


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_frozen_numbering_cdrs_and_all_site_classes(case):
    expected = json.loads((DATA / "expected.json").read_text())[case["id"]]
    result = check(case["chains"], case["scheme"], records=case["records"])
    assert result["scheme"] == case["scheme"] and result["ruleset"]
    for key in ("numbering", "consistency"):
        assert result["checks"][key]["status"] == expected.pop(key)
    actual = []
    for domain in result["domains"]:
        for loop in domain["cdrs"]:
            start, end = loop["start"], loop["end"]
            seq = case["chains"][domain["chain"]]
            assert seq[start - 1 : end] == loop["sequence"]
            actual.append(f"{domain['chain']}:{loop['name']}:{start}-{end}")
    assert sorted(actual) == sorted(expected.pop("cdr"))
    for kind, keys in expected.items():
        assert sorted(
            f"{s['chain']}:{s['position']}" for s in result["sites"] if s["kind"] == kind
        ) == sorted(keys)
    for site in result["sites"]:
        assert site["kind"] in expected
        assert case["chains"][site["chain"]][site["position"] - 1 :].startswith(site["motif"])


def test_chain_coordinates_are_not_numbering_labels_or_first_substring_matches():
    r = check({"Fab": "AAA" + L + "MM"}, regions={"VL": L})
    (domain,) = r["domains"]
    assert (domain["start"], domain["end"]) == (4, 110)
    loop = domain["cdrs"][1]
    assert (loop["sequence"], loop["start"], loop["first"], loop["last"]) == (
        "SAS",
        53,
        "L56",
        "L65",
    )
    assert r["sites"][-1]["position"] == 112 and r["sites"][-1]["label"] is None
    assert r["checks"]["numbering"]["status"] == "not_checked"


def test_insertion_labels_are_scheme_specific_and_not_raw_indices():
    vh = H[:31] + "T" + H[31:]
    kabat = check({"a": vh}, "Kabat")
    chothia = check({"a": vh}, "Chothia")
    assert kabat["domains"][0]["cdrs"][0]["last"] == "H35A"
    assert chothia["domains"][0]["cdrs"][0]["last"] == "H32"
    assert chothia["domains"][0]["cdrs"][0]["sequence"] == "GFNIKDTT"
    for report in (kabat, chothia):
        flag = next(s for s in report["sites"] if s["motif"] == "NG")
        assert (flag["position"], flag["label"], flag["region"]) == (56, "H54", "CDR2")
    extended = check({"VH": CASES[3]["chains"]["VH"]})
    (sequon,) = [s for s in extended["sites"] if s["kind"] == "n_glycosylation"]
    assert (sequon["position"], sequon["label"], sequon["region"]) == (104, "H111A", "CDR3")


def test_explicit_domains_in_one_chain_retain_independent_offsets():
    r = check({"scFv": L + "GGGGS" + H}, regions={"VH": H, "VL": L})
    assert [(d["kind"], d["start"]) for d in r["domains"]] == [("L", 1), ("H", 113)]
    assert r["domains"][1]["cdrs"][0]["start"] == 138


@pytest.mark.parametrize(
    ("chains", "regions"),
    [
        ({"fragment": H[:-11]}, {}),
        ({"unknown": "A" * 20 + "C" * 100}, {}),
        ({"a": H + H}, {"VH": H}),
        ({"a": H, "b": H}, {"VH": H}),
        ({"a": H.replace("WVR", "XVR")}, {}),
        ({"a": H}, {"fragment": H[10:70]}),
    ],
)
def test_ambiguous_or_missing_anchors_never_pass(chains, regions):
    r = check(chains, regions=regions)
    assert not r["domains"] and r["checks"]["cdr"]["status"] == "not_checked"
    assert r["checks"]["consistency"]["status"] == "not_checked"
    assert not any(s["kind"] == "unpaired_cysteine" for s in r["sites"])


def test_coverage_is_explicit_and_unknowns_do_not_create_sequons_or_pairs():
    r = check({"H": H + "CC", "other": "NXTC", "short": "NPS"})
    assert r["checks"]["cdr"]["status"] == "partial"
    assert r["checks"]["sites"]["status"] == "partial"
    assert not any(s["kind"] in {"n_glycosylation", "unpaired_cysteine"} for s in r["sites"])
    assert check({})["checks"]["sites"]["status"] == "not_checked"
    assert check({"a": "XXX"})["checks"]["sites"]["status"] == "not_checked"


def test_incomplete_and_mismatched_chains_do_not_count_as_identity():
    r = check(
        {"H": H, "L": L},
        records=[
            {"source": "v1", "chains": {"H": H}, "scheme": "unknown"},
            {"source": "v2", "chains": {"L": H, "H": L}, "scheme": "mixed"},
        ],
    )
    assert [r["status"] for r in r["comparisons"]] == ["not_checked", "mismatch"]
    assert r["checks"]["consistency"]["status"] == "flagged"
    assert r["checks"]["numbering"]["status"] == "flagged"
    assert (
        check({"H": H}, records=[{"source": "v", "chains": {"H": H}, "scheme": "unknown"}])[
            "checks"
        ]["numbering"]["status"]
        == "not_checked"
    )
    assert (
        check({"H": "ACDX"}, records=[{"source": "v", "chains": {"H": "ACDX"}}])["checks"][
            "consistency"
        ]["status"]
        == "not_checked"
    )


def test_invalid_input_cannot_silently_change_the_selected_scheme_or_region():
    with pytest.raises(ValueError):
        check({"H": H}, scheme="EU")
    with pytest.raises(ValueError):
        check({"H": H}, regions={"VH": L})
    with pytest.raises(ValueError):
        check({"H": "AA-33"})


@pytest.mark.parametrize("scheme", ["IMGT", "Kabat", "Chothia"])
def test_public_fabs_include_short_h3_and_framework_variants(scheme):
    panel = json.loads((DATA / "panel/development.json").read_text())
    for name, row in panel.items():
        result = check({name: row["sequence"]}, scheme)
        actual = [[loop["start"], loop["end"]] for d in result["domains"] for loop in d["cdrs"]]
        assert actual == row["cdr"][scheme], name


def test_incomplete_mapping_is_reported_per_site_class_and_truncation_is_explicit():
    r = check({"unknown": "NPSCCC"})
    assert r["site_checks"]["unpaired_cysteine"]["status"] == "not_checked"
    assert r["site_checks"]["n_glycosylation"]["status"] == "checked"
    assert not r["sites"]
    large = check({"long": "M" * 2500})
    assert large["site_checks"]["oxidation"]["count"] == 2500
    assert len(large["sites"]) < 2500 and "first" in large["checks"]["sites"]["detail"]


def test_undeclared_or_ambiguous_domains_do_not_look_fully_covered():
    r = check({"A": H, "B": L}, regions={"VH": H})
    assert r["checks"]["cdr"]["status"] == "partial"
    assert r["site_checks"]["unpaired_cysteine"]["status"] == "partial"


def test_repeated_insertions_and_ambiguous_fr4_call_for_manual_review():
    fake = H[:107] + H[-11:] + H[-11:]
    assert not check({"VH": fake})["domains"]
    assert len(check({"VH": H}, regions={"VH": H, "alias": H})["domains"]) == 0


def test_input_does_not_expand_non_ascii_characters_into_apparent_residues():
    from bioquorum.tools.antibody import SequenceInput

    with pytest.raises(ValueError):
        SequenceInput.model_validate({"chains": {"H": "NßT"}, "scheme": "IMGT"})
