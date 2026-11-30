"""Run the frozen single-pass versus two-stage ranking comparison and join blind ratings."""

import argparse
import asyncio
import json
import math
import os
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal

from filelock import AsyncFileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

from bioquorum.agent.hypotheses import check_suggestion, messages
from bioquorum.application import research, workspace
from bioquorum.core.enums import Classification, ModelRole
from bioquorum.core.hashing import canonical_json, sha256_bytes
from bioquorum.core.ids import new_id, utc_now
from bioquorum.models import ModelClient, ModelUnavailableError
from bioquorum.policy.secrets import SecretError, resolve_secret
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage.events import EventStore

if __package__:
    from . import v1_3_hypotheses_checkpoint as journal
else:
    import v1_3_hypotheses_checkpoint as journal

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
    if (
        price is None
        or window is None
        or window <= 0
        or any(not math.isfinite(p) or p <= 0 for p in price)
    ):
        raise ValueError(
            "Set the pinned worker's current input/output prices and full context window"
        )
    return (
        calls
        * (window * price[0] + SPEC["budget"]["max_output_tokens_per_call"] * price[1])
        / 1_000_000
    )


def _frozen_split(split: Split) -> tuple[list[dict], dict]:
    if split not in SPEC["split"]:
        raise ValueError("Unknown frozen evaluation split")
    cases = [
        json.loads((CASES / split / (cid + ".json")).read_text()) for cid in SPEC["split"][split]
    ]
    header = {
        "protocol_hash": sha256_bytes((CASES / "protocol.json").read_bytes()),
        "cases_hash": sha256_bytes(canonical_json(cases)),
    }
    lock = json.loads((CASES / "manifest.json").read_text())
    if (
        header["protocol_hash"] != lock["protocol"]
        or header["cases_hash"] != lock["material"][split]
        or [item["id"] for item in cases] != SPEC["split"][split]
    ):
        raise ValueError("Frozen protocol or case material changed")
    return cases, header


async def generate(
    out: Path,
    *,
    split: Split,
    client: ModelClient | None = None,
    approved_usd: float = 0,
    resume: bool = False,
) -> dict:
    mode = "live" if client is not None else "fixed-reply simulation"
    cases, material_hashes = _frozen_split(split)
    header = {"split": split, "mode": mode, **material_hashes}
    funding = {}
    if client is not None:
        if not math.isfinite(approved_usd) or approved_usd <= 0:
            raise ValueError("Live evaluation needs an explicit positive approved budget")
        model = SPEC["worker"]
        client = client.single_request(
            model, Classification.PUBLIC, output_tokens=SPEC["budget"]["max_output_tokens_per_call"]
        )
        quote = bound(client, 1)
        if quote * len(cases) * SPEC["budget"]["max_calls_per_case"] > approved_usd:
            raise ValueError("The worst-case quoted spend exceeds the approved budget")
        funding = {
            "worker": model,
            "approved_usd": approved_usd,
            "per_call_usd": quote,
            "prices": list(client.prices[model]),
            "context_window": client.router.config.context_windows[model],
        }
    out.mkdir(parents=True, exist_ok=True)
    try:
        async with AsyncFileLock(out / journal.LOCK, timeout=0):
            state = journal.prepare(out, cases, header, funding, resume)
            return await _run(out, state, cases, client)
    except Timeout as exc:
        raise ValueError("An evaluation is already running in this directory") from exc


def _can_fund_request(state: dict) -> bool:
    funding = state["funding"]
    quote = funding["per_call_usd"]
    charged = [
        call["usd"] if call["usd"] is not None else quote
        for case in state["cases"]
        for arm in case["calls"].values()
        for call in arm
    ]
    return math.fsum([*charged, quote]) <= funding["approved_usd"]


async def _request(
    out: Path,
    state: dict,
    calls: list[dict],
    client: ModelClient | None,
    question: str,
    rows: list[dict],
    prior: dict | None,
    session: str,
) -> dict:
    prompt = messages(question, rows, prior)
    call = {
        "request_id": new_id(),
        "started_at": utc_now().isoformat(),
        "status": "awaiting_receipt",
        "visible": [r["label"] for r in rows],
        "usage": None,
        "usd": None,
        "latency_ms": None,
        "raw": None,
    }
    calls.append(call)
    journal.save(out, state)
    try:
        if client is not None:
            async with asyncio.timeout(SPEC["budget"]["timeout_seconds_per_call"]):
                answer = await client.complete(
                    ModelRole.WORKER,
                    prompt,
                    session_id=session,
                    classification=Classification.PUBLIC,
                )
            call.update(
                usage=answer.usage,
                usd=answer.cost_usd,
                latency_ms=answer.latency_ms,
                model_call_id=answer.model_call_id,
            )
            raw = answer.message.text()
        else:
            raw = fixed_response(rows)
        check_recordable_json(raw)
        call.update(raw=raw, status="received")
    except (TimeoutError, ModelUnavailableError) as exc:
        call.update(status="unconfirmed", error=type(exc).__name__)
    except ValueError:
        call["status"] = "ValueError"
    journal.save(out, state)
    return call


async def _run(out: Path, state: dict, cases: list[dict], client: ModelClient | None) -> dict:
    reviewer, investigator = [], []
    completed_pairs = 0
    budget_exhausted = False
    for index, (case, plan) in enumerate(zip(cases, state["cases"], strict=True)):
        all_rows = plan["initial"] + plan["reveal"]
        arms = {}
        for arm in ("revision", "single") if index % 2 else ("single", "revision"):
            passes = [all_rows] if arm == "single" else [plan["initial"], all_rows]
            calls = plan["calls"][arm]
            prior = None
            for number, rows in enumerate(passes):
                if number < len(calls):
                    call = calls[number]
                    if call["status"] == "awaiting_receipt":
                        call["status"] = "unconfirmed"
                        journal.save(out, state)
                else:
                    if client is not None and not _can_fund_request(state):
                        budget_exhausted = True
                        prior = None
                        break
                    call = await _request(
                        out,
                        state,
                        calls,
                        client,
                        case["question"],
                        rows,
                        prior,
                        plan["sessions"][arm],
                    )
                if call["status"] not in ("received", "ok"):
                    prior = None
                    break
                keys = {item["key"] for item in prior["hypotheses"]} if prior else set()
                try:
                    draft = check_suggestion(call["raw"], {r["id"] for r in rows}, keys)
                except ValueError:
                    call["status"] = "ValueError"
                    journal.save(out, state)
                    prior = None
                    break
                prior = draft.model_dump(mode="json")
                if call["status"] == "received":
                    cited = {ref for h in draft.hypotheses for ref in h.support + h.counterevidence}
                    call.update(resolvable_unique_citations=len(cited), status="ok")
                    journal.save(out, state)
            arms[arm] = {"attempts": len(calls), "calls": calls, "answer": prior}
        mapping = plan["mapping"]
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
    header = state["header"]
    review = {**header, "cases": reviewer}
    digest = sha256_bytes(journal.encoded(review))
    artifacts = {
        "reviewer.json": review,
        "investigator.json": {**header, "packet_digest": digest, "cases": investigator},
    }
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
    artifacts["ballot-template.json"] = {"reviewer": "", "packet_digest": digest, "cases": template}
    calls = [
        call for case in investigator for arm in case["arms"].values() for call in arm["calls"]
    ]
    summary = {
        **header,
        "cases": len(cases),
        "complete_pairs": completed_pairs,
        "attempts": len(calls),
        "model_calls": len(calls) if client is not None else 0,
        "model_receipts": sum("model_call_id" in c for c in calls),
        "unconfirmed_requests": sum(c["status"] == "unconfirmed" for c in calls),
        "blind_review": "pending",
    }
    if budget_exhausted:
        summary["stop_reason"] = "budget_exhausted"
    summary["arm_usage"] = {}
    for arm in ("single", "revision"):
        observations = [call for case in investigator for call in case["arms"][arm]["calls"]]
        costs = [c["usd"] for c in observations if c["usd"] is not None]
        metrics = {"known_usd": math.fsum(costs) if costs else None}
        for field in ("usd", "latency_ms"):
            values = [call[field] for call in observations]
            metrics[field] = sum(values) if all(v is not None for v in values) else None
        for field in ("input_tokens", "output_tokens"):
            values = [(call["usage"] or {}).get(field) for call in observations]
            known = [value for value in values if value is not None]
            metrics[field] = sum(known) if len(known) == len(values) else None
        summary["arm_usage"][arm] = {"attempts": len(observations), **metrics}
    artifacts["summary.json"] = summary
    hashes = {name: sha256_bytes(journal.encoded(data)) for name, data in artifacts.items()}
    if "artifacts" in state:
        if hashes != state["artifacts"]:
            raise ValueError("Generated reports differ from the completed evaluation checkpoint")
    else:
        state["artifacts"] = hashes
        journal.save(out, state)
    for name, data in artifacts.items():
        journal.write_report(out / name, data, resume=True)
    if budget_exhausted:
        raise ValueError(
            "The remaining original budget cannot cover another request; partial reports saved"
        )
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
    cases, header = _frozen_split(raw["split"])
    if any(raw[k] != v for k, v in header.items()) or [r["id"] for r in raw["cases"]] != [
        case["id"] for case in cases
    ]:
        raise ValueError("The scored cases must match the complete frozen split")
    for blind, original, case in zip(presented["cases"], raw["cases"], cases, strict=True):
        content = [{"id": row["label"], "text": row["text"]} for row in blind["evidence"]]
        if (
            blind["question"] != case["question"]
            or content != case["initial"] + case["reveal"]
            or blind["review_note"] != case["review_note"]
        ):
            raise ValueError(
                "Reviewed questions, observations and rubric must match the frozen case"
            )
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
    if (out / journal.CHECKPOINT).exists():
        hashes = journal.load(out).get("artifacts", {})
        for name in ("reviewer.json", "investigator.json"):
            if hashes.get(name) != sha256_bytes((out / name).read_bytes()):
                raise ValueError(f"{name} differs from the completed evaluation checkpoint")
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
    parser.add_argument("--resume", action="store_true", help="Continue the original frozen run")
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
        journal.write_report(args.out / "reviewed.json", report)
    elif args.live:
        import tomllib

        if args.config is None:
            parser.error("--live requires --config and --approved-usd")
        with tempfile.TemporaryDirectory() as folder:
            ws = workspace.init_project(Path(folder), classification=Classification.PUBLIC)
            ws.config = tomllib.loads(args.config.read_text())
            client = research.model_client(ws, EventStore(ws.database()))
            provider = ws.models_config().providers.get("openai")
            official_url = "https://api.openai.com/v1"
            if (
                client.cassette
                or provider is None
                or provider.kind != "openai"
                or provider.base_url is not None
                or os.environ.get("OPENAI_BASE_URL", official_url).rstrip("/") != official_url
                or provider.api != "responses"
            ):
                parser.error(
                    "Live protocol requires the official OpenAI Responses endpoint without a cassette"
                )
            if not (args.resume and "artifacts" in journal.load(args.out)):
                try:
                    has_key = bool(resolve_secret(provider.api_key))
                except SecretError:
                    has_key = False
                if not has_key:
                    parser.error("Live protocol requires a configured OpenAI API credential")
            report = asyncio.run(
                generate(
                    args.out,
                    split=args.split,
                    client=client,
                    approved_usd=args.approved_usd,
                    resume=args.resume,
                )
            )
    else:
        report = asyncio.run(generate(args.out, split=args.split, resume=args.resume))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
