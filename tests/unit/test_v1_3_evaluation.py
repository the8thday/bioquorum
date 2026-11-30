import json

import pytest
from evals.v1_3_hypotheses import generate, score


@pytest.mark.anyio
async def test_offline_replay_keeps_arms_and_rubric_separate(tmp_path):
    result = await generate(tmp_path, split="confirmation")
    assert result["cases"] == 3 and result["model_calls"] == 0
    reviewer = json.loads((tmp_path / "reviewer.json").read_text())
    investigator = json.loads((tmp_path / "investigator.json").read_text())
    assert all(set(row["answers"]) == {"A", "B"} for row in reviewer["cases"])
    assert "mapping" not in reviewer
    for row in investigator["cases"]:
        assert row["arms"]["single"]["attempts"] == 1
        assert row["arms"]["revision"]["attempts"] == 2
        assert "obs-c" not in row["arms"]["revision"]["calls"][0]["visible"]
    with pytest.raises(ValueError):
        score(tmp_path, {"cases": []})


@pytest.mark.anyio
async def test_blind_ballot_join_retains_tie_and_verifies_packet(tmp_path):
    await generate(tmp_path, split="development")
    mapping = json.loads((tmp_path / "investigator.json").read_text())
    rubric = {
        "explanation_count": 2,
        "falsifiable_predictions": 1,
        "missed_counterevidence": 1,
        "uncertainty_retained": True,
    }
    ballot = {
        "reviewer": "Fixture",
        "packet_digest": mapping["packet_digest"],
        "cases": [
            {
                "id": "calibration",
                "outcome": "tie",
                "reason": "Identical response.",
                "arms": {"A": rubric, "B": rubric},
            }
        ],
    }
    assert score(tmp_path, ballot)["outcomes"] == {"tie": 1}
    with pytest.raises(ValueError, match="packet"):
        score(tmp_path, {**ballot, "packet_digest": "wrong"})
    with pytest.raises(ValueError, match="exactly once"):
        score(tmp_path, {**ballot, "cases": []})
    first = mapping["cases"][0]
    first["arms"]["single"]["answer"]["reason"] = "A distinct final answer"
    data = json.loads((tmp_path / "reviewer.json").read_text())
    label = next(label for label, arm in first["mapping"].items() if arm == "single")
    data["cases"][0]["answers"][label] = first["arms"]["single"]["answer"]
    packet = json.dumps(data).encode()
    from bioquorum.core.hashing import sha256_bytes

    ballot["packet_digest"] = mapping["packet_digest"] = sha256_bytes(packet)
    (tmp_path / "reviewer.json").write_bytes(packet)
    assignment = first["mapping"]
    assignment["A"], assignment["B"] = assignment["B"], assignment["A"]
    (tmp_path / "investigator.json").write_text(json.dumps(mapping))
    with pytest.raises(ValueError, match="assignment"):
        score(tmp_path, ballot)
