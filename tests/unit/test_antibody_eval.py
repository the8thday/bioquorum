import json
from shutil import copytree

import pytest
from evals.v1_6_antibody import FIXTURES, _calls, evaluate, load_fixtures, score

from bioquorum.core.hashing import sha256_file


def _row(**changes):
    return {
        "cdr": ["H:CDR1:31-35"],
        "deamidation": ["H:55"],
        "isomerization": [],
        "oxidation": [],
        "n_glycosylation": [],
        "unpaired_cysteine": [],
        "numbering": "not_checked",
        "consistency": "checked",
        **changes,
    }


def test_score_uses_chain_coordinates_even_when_numbering_labels_differ():
    report = {
        "checks": {"numbering": {"status": "not_checked"}, "consistency": {"status": "checked"}},
        "domains": [
            {
                "chain": "heavy",
                "cdrs": [
                    {"name": "CDR1", "start": 26, "end": 33, "first": "H27", "last": "H38"},
                ],
            }
        ],
        "sites": [{"chain": "heavy", "kind": "deamidation", "position": 55, "label": "H54"}],
    }
    assert _calls(report) == _row(cdr=["heavy:CDR1:26-33"], deamidation=["heavy:55"])


def test_wrong_spans_chains_and_duplicate_sites_count_by_case():
    expected = {"x": _row(), "y": _row()}
    actual = {
        "x": _row(cdr=["H:CDR1:30-35"], deamidation=["H:55", "H:55"], numbering="checked"),
        "y": _row(deamidation=["L:55"]),
    }
    result = score(expected, actual)
    counts = result["counts"]
    assert counts["deamidation"] == {"tp": 1, "fn": 1, "fp": 2}
    assert counts["cdr"] == counts["numbering"] == {"tp": 1, "fn": 1, "fp": 1}
    assert counts["consistency"] == {"tp": 2, "fn": 0, "fp": 0}
    assert counts["oxidation"] == {"tp": 0, "fn": 0, "fp": 0}
    assert result["differences"]["x"]["numbering"] == {
        "missed": ["not_checked"],
        "extra": ["checked"],
    }
    assert result["differences"]["x"]["deamidation"] == {"missed": [], "extra": ["H:55"]}
    assert result["differences"]["y"]["deamidation"] == {"missed": ["H:55"], "extra": ["L:55"]}


@pytest.mark.parametrize(
    "actual",
    [
        {"y": _row()},
        {"x": {}},
        {"x": _row(extra=[])},
        {"x": _row(cdr="H:CDR1:31-35")},
        {"x": _row(numbering=[])},
        {"x": _row(consistency="passed")},
    ],
)
def test_refuse_incompatible_cases_and_columns(actual):
    with pytest.raises(ValueError):
        score({"x": _row()}, actual)


def test_frozen_manifest_rejects_changes_and_missing_digests(tmp_path):
    root = copytree(FIXTURES, tmp_path / "fixtures")
    (root / "model-output.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match=r"model-output\.json"):
        load_fixtures(root)
    (root / "SHA256SUMS").write_bytes(b"")
    with pytest.raises(ValueError):
        load_fixtures(root)


@pytest.mark.parametrize("invalid", [[], {"a": {}}, None])
def test_model_response_requires_an_object_with_all_fixture_ids(tmp_path, invalid):
    root = copytree(FIXTURES, tmp_path / "fixtures")
    model = root / "model-output.json"
    model.write_text(json.dumps(invalid))
    manifest = root / "SHA256SUMS"
    manifest.write_text(
        manifest.read_text().replace(sha256_file(FIXTURES / model.name), sha256_file(model))
    )
    with pytest.raises(ValueError):
        load_fixtures(root)


@pytest.mark.anyio
async def test_replay_includes_unchecked_cases_and_scores_both_arms_offline():
    result = await evaluate()
    assert result == json.loads((FIXTURES / "observed.json").read_text())
    assert result["model_calls"] == 0
    assert set(result["cases"]) == set("abcdefgh")
    assert result["cases"]["f"]["numbering"] == "not_checked"
    assert result["cases"]["h"]["consistency"] == "not_checked"
    for arm in ("deterministic", "model"):
        counts = result[arm]["counts"]
        assert counts["numbering"]["tp"] + counts["numbering"]["fn"] == 8
        assert counts["cdr"]["tp"] + counts["cdr"]["fn"] == 21


@pytest.mark.anyio
async def test_public_panel_accounts_for_each_boundary_and_abstention():
    result = await evaluate()
    for split, total in [("development", 54), ("heldout", 72)]:
        counts = result["panel"][split]["deterministic"]
        assert counts["expected"] == total
        assert counts["matched"] + counts["wrong"] + counts["not_checked"] == total
        if split == "development":
            assert counts["matched"] == total
    frozen = result["panel"]["heldout"]
    assert frozen["deterministic"]["matched"] == 54
    assert frozen["deterministic"]["wrong"] == 9
    assert frozen["deterministic"]["not_checked"] == 9
    cross = frozen["anarcii"]
    assert cross["deterministic"]["matched"] == 63
    assert cross["deterministic"]["wrong"] == 0
    assert cross["deterministic"]["not_checked"] == 9
    assert cross["model"]["matched"] == 64
    assert {d["chain"] for d in cross["reference_disagreements"]} == {"5X8M_3"}
    model = result["panel"]["heldout"]["model"]
    assert model["expected"] == 72
    assert model["matched"] + model["wrong"] + model["not_checked"] == 72
