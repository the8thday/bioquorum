"""Run the frozen single-pass versus two-stage ranking comparison and join blind ratings."""

import argparse
import asyncio
import json
import math
import secrets
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from bioquorum.agent.hypotheses import check_suggestion, messages
from bioquorum.application import research, workspace
from bioquorum.core.enums import Classification, ModelRole
from bioquorum.core.hashing import canonical_json, sha256_bytes
from bioquorum.core.ids import new_id
from bioquorum.models import ModelClient, ModelUnavailableError
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage.events import EventStore

CASES = Path(__file__).parent / "questions/v1_3"
SPEC = json.loads((CASES / "protocol.json").read_text())
Split = Literal["development", "confirmation"]


class Scores(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    explanation_count: int = Field(ge=0, le=8)
    falsifiable_predictions: int = Field(ge=0, le=8)
    missed_counterevidence: int = Field(ge=0)
    uncertainty_retained: bool


class Rating(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    outcome: Literal["A", "B", "tie", "insufficient", "incomplete"]
    reason: str = Field(min_length=1)
    arms: dict[str, Scores]


class Ballot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reviewer: str = Field(min_length=1)
    packet_digest: str
    cases: list[Rating]


def write(path: Path, data: dict):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False, allow_nan=False)
        file.write("\n")


def fixed_response(rows: list[dict]) -> str:
    """The same canned response for both arms, exercising the wire format only."""
    variants = []
    for key in ("measurement", "specimen"):
        variants.append(
            dict(
                key=key,
                title=f"{key.capitalize()} explanation",
                prediction="An independent repeat changes the signal.",
                support=[rows[0]["id"]],
                counterevidence=[],
                strongest_counterargument="The observations are limited.",
                missing_observation="Independent crossed repeat",
                demote_if="Signal tracks the other factor.",
                rank=1,
                status="active",
            )
        )
    return json.dumps(
        dict(
            hypotheses=variants,
            reason="No distinction in this synthetic reply.",
            next_observation="Cross the factors.",
            stop_reason=None,
        )
    )


def bound(client: ModelClient, calls: int) -> float:
    """Conservatively reserve a full declared context window for every input."""
    spec = SPEC["worker"]
    price = client.prices.get(spec)
    window = client.router.config.context_windows.get(spec)
    if price is None or not window or any(not math.isfinite(p) or p <= 0 for p in price):
        raise ValueError(
            "Set the pinned worker's current input/output prices and full context window"
        )
    return (
        calls
        * (window * price[0] + SPEC["budget"]["max_output_tokens_per_call"] * price[1])
        / 1_000_000
    )


async def generate(
    out: Path, *, split: Split, client: ModelClient | None = None, approved_usd: float = 0
) -> dict:
    mode = "live" if client is not None else "fixed-reply simulation"
    cases = [
        json.loads((CASES / split / (cid + ".json")).read_text()) for cid in SPEC["split"][split]
    ]
    lock = json.loads((CASES / "manifest.json").read_text())
    if (
        sha256_bytes((CASES / "protocol.json").read_bytes()) != lock["protocol"]
        or sha256_bytes(canonical_json(cases)) != lock["material"][split]
    ):
        raise ValueError("Frozen protocol or case material changed")
    if [item["id"] for item in cases] != SPEC["split"][split]:
        raise ValueError("Case manifest differs from frozen protocol")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("Use an empty output directory for each split and run")
    if client is not None:
        if not math.isfinite(approved_usd) or approved_usd <= 0:
            raise ValueError("Live evaluation needs an explicit positive approved budget")
        client = client.single_request(
            SPEC["worker"],
            Classification.PUBLIC,
            output_tokens=SPEC["budget"]["max_output_tokens_per_call"],
        )
        if bound(client, len(cases) * SPEC["budget"]["max_calls_per_case"]) > approved_usd:
            raise ValueError("The worst-case quoted spend exceeds the approved budget")
    reviewer, investigator = [], []
    call_count = attempts = completed_pairs = 0
    for index, case in enumerate(cases):
        split_rows = {}
        for name in ("initial", "reveal"):
            split_rows[name] = [
                {"id": new_id(), "label": row["id"], "text": row["text"]} for row in case[name]
            ]
        all_rows = split_rows["initial"] + split_rows["reveal"]
        arms = {}
        for arm in ("revision", "single") if index % 2 else ("single", "revision"):
            passes = [all_rows] if arm == "single" else [split_rows["initial"], all_rows]
            calls, prior = [], None
            sid = new_id()
            for rows in passes:
                prompt = messages(case["question"], rows, prior)
                # Only these messages reach the worker. Review notes and assignment never enter.
                call = {
                    "visible": [r["label"] for r in rows],
                    "usage": None,
                    "usd": None,
                    "latency_ms": None,
                    "raw": None,
                }
                attempts += 1
                try:
                    if client is not None:
                        call_count += 1
                        async with asyncio.timeout(SPEC["budget"]["timeout_seconds_per_call"]):
                            answer = await client.complete(
                                ModelRole.WORKER,
                                prompt,
                                session_id=sid,
                                classification=Classification.PUBLIC,
                            )
                        call.update(
                            usage=answer.usage, usd=answer.cost_usd, latency_ms=answer.latency_ms
                        )
                        raw = answer.message.text()
                    else:
                        raw = fixed_response(rows)
                    check_recordable_json(raw)
                    call["raw"] = raw
                    keys = {item["key"] for item in prior["hypotheses"]} if prior else set()
                    draft = check_suggestion(raw, {r["id"] for r in rows}, keys)
                    prior = draft.model_dump(mode="json")
                    cited = {ref for h in draft.hypotheses for ref in h.support + h.counterevidence}
                    call["resolvable_unique_citations"] = len(cited)
                    call["status"] = "ok"
                except (ValueError, TimeoutError, ModelUnavailableError) as exc:
                    # Keep invalid and unavailable answers in their assigned arms.
                    call.update(status=type(exc).__name__)
                    prior = None
                calls.append(call)
                if prior is None:
                    break
            arms[arm] = {"attempts": len(calls), "calls": calls, "answer": prior}
        order = ["single", "revision"]
        secrets.SystemRandom().shuffle(order)
        mapping = dict(zip(("A", "B"), order, strict=True))
        reviewer.append(
            {
                "id": case["id"],
                "question": case["question"],
                "evidence": all_rows,
                "review_note": case["review_note"],
                "answers": {label: arms[arm]["answer"] for label, arm in mapping.items()},
            }
        )
        investigator.append(
            {
                "id": case["id"],
                "question": case["question"],
                "evidence": all_rows,
                "mapping": mapping,
                "arms": arms,
            }
        )
        completed_pairs += int(all(arm["answer"] is not None for arm in arms.values()))
    header = {
        "split": split,
        "mode": mode,
        "protocol_hash": sha256_bytes((CASES / "protocol.json").read_bytes()),
        "cases_hash": sha256_bytes(canonical_json(cases)),
    }
    write(out / "reviewer.json", {**header, "cases": reviewer})
    digest = sha256_bytes((out / "reviewer.json").read_bytes())
    write(out / "investigator.json", {**header, "packet_digest": digest, "cases": investigator})
    template = []
    for pair in reviewer:
        metrics = {
            label: {
                "explanation_count": len(answer["hypotheses"]),
                "falsifiable_predictions": None,
                "missed_counterevidence": None,
                "uncertainty_retained": None,
            }
            for label, answer in pair["answers"].items()
            if answer is not None
        }
        template.append(
            {
                "id": pair["id"],
                "outcome": "incomplete" if len(metrics) < 2 else None,
                "reason": "",
                "arms": metrics,
            }
        )
    write(
        out / "ballot-template.json", {"reviewer": "", "packet_digest": digest, "cases": template}
    )
    summary = {
        **header,
        "cases": len(cases),
        "complete_pairs": completed_pairs,
        "attempts": attempts,
        "model_calls": call_count,
        "blind_review": "pending",
    }
    summary["arm_usage"] = {}
    for arm in ("single", "revision"):
        observations = [call for case in investigator for call in case["arms"][arm]["calls"]]
        metrics = {}
        for field in ("usd", "latency_ms"):
            values = [call[field] for call in observations]
            metrics[field] = sum(values) if all(v is not None for v in values) else None
        for field in ("input_tokens", "output_tokens"):
            values = [(call["usage"] or {}).get(field) for call in observations]
            metrics[field] = sum(values) if all(v is not None for v in values) else None
        summary["arm_usage"][arm] = {"attempts": len(observations), **metrics}
    write(out / "summary.json", summary)
    return summary


def score(out: Path, supplied: dict) -> dict:
    ballot = Ballot.model_validate(supplied)
    raw = json.loads((out / "investigator.json").read_text())
    packet = (out / "reviewer.json").read_bytes()
    digest = sha256_bytes(packet)
    presented = json.loads(packet)
    if any(raw[key] != presented[key] for key in ("protocol_hash", "cases_hash", "split", "mode")):
        raise ValueError("Review packet and investigator run disagree")
    if [row["id"] for row in presented["cases"]] != [row["id"] for row in raw["cases"]]:
        raise ValueError("Review packet and investigator cases disagree")
    for blind, original in zip(presented["cases"], raw["cases"], strict=True):
        if blind["question"] != original["question"] or blind["evidence"] != original["evidence"]:
            raise ValueError("Blinded question or source packet differs from the recorded run")
        mapping = original["mapping"]
        if set(mapping) != {"A", "B"} or set(mapping.values()) != {"single", "revision"}:
            raise ValueError("Invalid blinded arm assignment")
        if any(
            blind["answers"][label] != original["arms"][arm]["answer"]
            for label, arm in mapping.items()
        ):
            raise ValueError("Blinded answers do not match the recorded assignment")
    if ballot.packet_digest != digest or raw["packet_digest"] != digest:
        raise ValueError("Ballot or mapping does not match the blinded packet")
    rows = {item["id"]: item for item in raw["cases"]}
    if len(ballot.cases) != len(rows) or {row.id for row in ballot.cases} != rows.keys():
        raise ValueError("Rate each assigned pair exactly once")
    counts, detail = Counter(), []
    for rating in ballot.cases:
        row = rows[rating.id]
        mapping = row["mapping"]
        complete = {
            label for label, arm in mapping.items() if row["arms"][arm]["answer"] is not None
        }
        if complete != rating.arms.keys() or (
            (len(complete) < 2) != (rating.outcome == "incomplete")
        ):
            raise ValueError("Rate completed arms and retain incomplete pairs")
        metrics = {}
        for label, scores in rating.arms.items():
            arm = mapping[label]
            if scores.falsifiable_predictions > scores.explanation_count:
                raise ValueError("Prediction count exceeds the number of explanations")
            if scores.explanation_count != len(row["arms"][arm]["answer"]["hypotheses"]):
                raise ValueError("Explanation count differs from the presented answer")
            metrics[arm] = scores.model_dump()
        winner = mapping.get(rating.outcome, rating.outcome)
        counts[winner] += 1
        detail.append(
            {"id": rating.id, "outcome": winner, "reason": rating.reason, "arms": metrics}
        )
    return {
        "split": raw["split"],
        "mode": raw["mode"],
        "reviewer": ballot.reviewer,
        "packet_digest": digest,
        "outcomes": dict(counts),
        "cases": detail,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["development", "confirmation"], default="development")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--approved-usd", type=float, default=0)
    parser.add_argument(
        "--config",
        type=Path,
        help="Explicit TOML provider and official model pricing for a paid run",
    )
    parser.add_argument("--ballot", type=Path, help="Join a completed independent reviewer ballot")
    args = parser.parse_args()
    if args.ballot:
        report = score(args.out, json.loads(args.ballot.read_text()))
        write(args.out / "reviewed.json", report)
    elif args.live:
        import tomllib

        if args.config is None:
            parser.error("--live requires --config and --approved-usd")
        with tempfile.TemporaryDirectory() as folder:
            ws = workspace.init_project(Path(folder), classification=Classification.PUBLIC)
            ws.config = tomllib.loads(args.config.read_text())
            client = research.model_client(ws, EventStore(ws.database()))
            if (
                client.cassette
                or ws.models_config().providers["openai"].kind != "openai"
                or ws.models_config().providers["openai"].base_url is not None
            ):
                parser.error(
                    "Live protocol requires the official OpenAI provider without a cassette"
                )
            report = asyncio.run(
                generate(args.out, split=args.split, client=client, approved_usd=args.approved_usd)
            )
    else:
        report = asyncio.run(generate(args.out, split=args.split))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
