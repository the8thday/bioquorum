import asyncio
import json
import sys
from functools import partial
from types import SimpleNamespace
from typing import cast

import pytest
from evals.v1_3_hypotheses import fixed_response, generate, score

from bioquorum.core.messages import Message
from bioquorum.models import ModelClient


@pytest.mark.parametrize(
    ("problem", "error"),
    [
        ("endpoint", "official OpenAI"),
        ("credential", "credential"),
        ("chat", "Responses"),
    ],
)
def test_live_cli_rejects_invalid_provider_before_enrolling(
    tmp_path, monkeypatch, capsys, problem, error
):
    from evals import v1_3_hypotheses as runner

    out = tmp_path / "trial"
    config = tmp_path / "model.toml"
    config.write_text(
        '[providers.openai]\napi_key = "env:BQ_EVAL_FIXTURE_TOKEN"\n'
        + ('api = "chat"\n' if problem == "chat" else "")
    )
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("BQ_MODEL_CASSETTE", raising=False)
    if problem == "endpoint":
        monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:1/v1")
    if problem == "credential":
        monkeypatch.delenv("BQ_EVAL_FIXTURE_TOKEN", raising=False)
    else:
        monkeypatch.setenv("BQ_EVAL_FIXTURE_TOKEN", "offline-test-credential")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "v1_3_hypotheses",
            "--out",
            str(out),
            "--live",
            "--config",
            str(config),
            "--approved-usd",
            "1",
        ],
    )

    async def unexpected(*args, **kwargs):
        pytest.fail("Invalid connection started a frozen trial")

    monkeypatch.setattr(runner, "generate", unexpected)
    with pytest.raises(SystemExit):
        runner.main()
    assert error in capsys.readouterr().err
    assert not out.exists()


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


class CountingWorker:
    """An offline transport that can lose one receipt after accepting a request."""

    def __init__(self, *, interrupt_at=None):
        model = "openai:gpt-6.2-sol"
        self.prices = {model: (1, 1)}
        self.router = SimpleNamespace(config=SimpleNamespace(context_windows={model: 4096}))
        self.sent = []
        self.interrupt_at = interrupt_at
        self.block: asyncio.Event | None = None
        self.entered: asyncio.Event | None = None

    def single_request(self, *args, **kwargs):
        return self

    async def complete(self, role, prompt, *, session_id, classification):
        packet = json.loads(prompt[1].text().splitlines()[1])
        self.sent.append((session_id, packet))
        if self.block and self.entered:
            self.entered.set()
            await self.block.wait()
        if self.interrupt_at == len(self.sent):
            raise RuntimeError("Process interrupted after dispatch")
        return SimpleNamespace(
            message=Message.assistant(fixed_response(packet["evidence"])),
            cost_usd=0.001,
            usage={"input_tokens": 256, "output_tokens": 744},
            latency_ms=7,
            model_call_id="test-receipt",
        )


@pytest.mark.anyio
async def test_recovery_keeps_frozen_assignment_and_unknown_charges(tmp_path):
    fake = CountingWorker(interrupt_at=4)
    run = partial(
        generate, tmp_path, split="confirmation", client=cast(ModelClient, fake), approved_usd=1
    )
    with pytest.raises(RuntimeError, match="interrupted"):
        await run()
    checkpoint = tmp_path / "checkpoint.json"
    before = json.loads(checkpoint.read_text())["state"]
    assert len(fake.sent) == 4
    assert not (tmp_path / "reviewer.json").exists()
    with pytest.raises(ValueError):
        await run(approved_usd=2, resume=True)
    with pytest.raises(ValueError):
        await run(split="development", resume=True)
    with pytest.raises(ValueError):
        await run(client=None, resume=True)
    fake.prices["openai:gpt-6.2-sol"] = (2, 1)
    with pytest.raises(ValueError):
        await run(resume=True)
    fake.prices["openai:gpt-6.2-sol"] = (1, 1)
    assert len(fake.sent) == 4
    result = await run(resume=True)
    assert result["complete_pairs"] == 2
    assert result["unconfirmed_requests"] == 1
    assert result["attempts"] == result["model_calls"] == len(fake.sent) == 8
    assert len(set((sid, json.dumps(p)) for sid, p in fake.sent)) == 8
    assert result["arm_usage"]["revision"]["usd"] is None
    assert result["arm_usage"]["revision"]["known_usd"] == pytest.approx(0.004)
    private = json.loads((tmp_path / "investigator.json").read_text())
    for original, case in zip(before["cases"], private["cases"], strict=True):
        assert original["mapping"] == case["mapping"]
        assert original["initial"] + original["reveal"] == case["evidence"]
    unknown = private["cases"][1]["arms"]["revision"]
    assert unknown["answer"] is None and unknown["calls"][0]["status"] == "unconfirmed"
    assert unknown["calls"][0]["usd"] is None
    contents = {name: (tmp_path / name).read_bytes() for name in ("reviewer.json", "summary.json")}
    (tmp_path / "summary.json").unlink()
    assert await run(resume=True) == result
    assert len(fake.sent) == 8
    assert all((tmp_path / name).read_bytes() == saved for name, saved in contents.items())
    (tmp_path / "reviewer.json").write_text("{}")
    with pytest.raises(ValueError, match="differs"):
        await run(resume=True)
    assert (tmp_path / "reviewer.json").read_text() == "{}"


@pytest.mark.anyio
async def test_resume_rejects_corrupted_checkpoint_and_legacy_directory(tmp_path):
    await generate(tmp_path, split="development")
    checkpoint = tmp_path / "checkpoint.json"
    wrapped = json.loads(checkpoint.read_text())
    wrapped["state"]["cases"][0]["mapping"] = {"A": "single", "B": "single"}
    checkpoint.write_text(json.dumps(wrapped))
    with pytest.raises(ValueError, match="checkpoint"):
        await generate(tmp_path, split="development", resume=True)
    checkpoint.unlink()
    with pytest.raises(ValueError, match="checkpoint"):
        await generate(tmp_path, split="development", resume=True)
    with pytest.raises(ValueError, match="empty"):
        await generate(tmp_path, split="development")


@pytest.mark.anyio
async def test_two_generators_cannot_dispatch_the_same_call(tmp_path):
    fake = CountingWorker()
    fake.block = asyncio.Event()
    fake.entered = asyncio.Event()
    run = partial(
        generate, tmp_path, split="development", client=cast(ModelClient, fake), approved_usd=1
    )
    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(fake.entered.wait(), timeout=4)
        with pytest.raises(ValueError, match="already running"):
            await run(resume=True)
        assert len(fake.sent) == 1
    finally:
        fake.block.set()
        await task
    assert len(fake.sent) == 3


def test_cli_recovers_after_process_exit_and_releases_writer_lock(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    arguments = ["--split", "confirmation", "--out", str(tmp_path)]
    interrupted = """
import os
from evals import v1_3_hypotheses as runner
original = runner.fixed_response
count = 0
def interrupt(rows):
    global count
    count += 1
    if count == 4:
        os._exit(73)
    return original(rows)
runner.fixed_response = interrupt
runner.main()
"""
    first = subprocess.run(
        [sys.executable, "-c", interrupted, *arguments], cwd=root, capture_output=True, timeout=30
    )
    assert first.returncode == 73
    result = subprocess.run(
        [sys.executable, "evals/v1_3_hypotheses.py", *arguments, "--resume"],
        cwd=root,
        capture_output=True,
        timeout=30,
        check=True,
    )
    summary = json.loads(result.stdout)
    assert (summary["model_calls"], summary["complete_pairs"], summary["attempts"]) == (0, 2, 8)
    assert summary["unconfirmed_requests"] == 1


@pytest.mark.anyio
async def test_resume_parses_durable_receipt_without_dispatch(tmp_path, monkeypatch):
    from evals import v1_3_hypotheses as runner

    original = runner.check_suggestion

    def interrupt_after_receipt(*args):
        raise RuntimeError("stopped before parsing")

    fake = CountingWorker()
    run = partial(
        generate, tmp_path, split="development", client=cast(ModelClient, fake), approved_usd=1
    )
    monkeypatch.setattr(runner, "check_suggestion", interrupt_after_receipt)
    with pytest.raises(RuntimeError, match="before parsing"):
        await run()
    state = json.loads((tmp_path / "checkpoint.json").read_text())["state"]
    call = state["cases"][0]["calls"]["single"][0]
    assert call["status"] == "received" and call["raw"] and call["usd"] == 0.001
    monkeypatch.setattr(runner, "check_suggestion", original)
    summary = await run(resume=True)
    assert len(fake.sent) == summary["model_receipts"] == 3
    assert summary["complete_pairs"] == 1 and summary["unconfirmed_requests"] == 0


@pytest.mark.anyio
async def test_resume_keeps_remaining_budget_after_unexpected_provider_cost(tmp_path):
    class ExpensiveReceipt(CountingWorker):
        async def complete(self, *args, **kwargs):
            answer = await super().complete(*args, **kwargs)
            answer.cost_usd = 0.019
            return answer

    fake = ExpensiveReceipt()
    run = partial(
        generate, tmp_path, split="development", client=cast(ModelClient, fake), approved_usd=0.02
    )
    for resume in (False, True):
        with pytest.raises(ValueError, match="remaining original budget"):
            await run(resume=resume)
        assert len(fake.sent) == 1
        summary = json.loads((tmp_path / "summary.json").read_bytes())
        assert summary["stop_reason"] == "budget_exhausted"
        assert (summary["cases"], summary["complete_pairs"], summary["model_receipts"]) == (1, 0, 1)
        ballot = json.loads((tmp_path / "ballot-template.json").read_bytes())
        ballot["reviewer"] = "Fixture"
        (partial_pair,) = ballot["cases"]
        partial_pair["reason"] = "The other arm exceeded the remaining budget."
        (received_arm,) = partial_pair["arms"].values()
        received_arm.update(
            falsifiable_predictions=1, missed_counterevidence=0, uncertainty_retained=True
        )
        assert score(tmp_path, ballot)["outcomes"] == {"incomplete": 1}


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["omit_case", "review_note", "evidence_text"])
async def test_legacy_score_requires_all_frozen_cases_and_review_material(tmp_path, change):
    from bioquorum.core.hashing import sha256_bytes

    await generate(tmp_path, split="confirmation")
    (tmp_path / "checkpoint.json").unlink()
    packet = json.loads((tmp_path / "reviewer.json").read_bytes())
    investigator = json.loads((tmp_path / "investigator.json").read_bytes())
    ballot = json.loads((tmp_path / "ballot-template.json").read_bytes())
    ballot["reviewer"] = "independent fixture"
    for item in ballot["cases"]:
        item.update(outcome="tie", reason="Equivalent fixture responses")
        for arm in item["arms"].values():
            arm.update(
                falsifiable_predictions=1, missed_counterevidence=0, uncertainty_retained=True
            )
    assert score(tmp_path, ballot)["outcomes"] == {"tie": 3}
    if change == "omit_case":
        for doc in (packet, investigator, ballot):
            doc["cases"].pop()
    elif change == "review_note":
        packet["cases"][0]["review_note"] = packet["cases"][1]["review_note"]
    else:
        for doc in (packet, investigator):
            doc["cases"][0]["evidence"][0]["text"] = doc["cases"][1]["evidence"][0]["text"]
    raw = json.dumps(packet).encode()
    ballot["packet_digest"] = investigator["packet_digest"] = sha256_bytes(raw)
    (tmp_path / "reviewer.json").write_bytes(raw)
    (tmp_path / "investigator.json").write_text(json.dumps(investigator))
    with pytest.raises(ValueError, match="frozen"):
        score(tmp_path, ballot)
