"""Build an optional model draft from a researcher's exact evidence selection."""

import asyncio
import json
from typing import Self

from filelock import AsyncFileLock
from pydantic import BaseModel, ConfigDict, Field, model_validator

from bioquorum.agent.budget import Budget
from bioquorum.agent.hypotheses import check_suggestion, messages
from bioquorum.application import hypotheses
from bioquorum.application.controls import ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.core import events as ev
from bioquorum.core.enums import ModelRole, PermissionClass
from bioquorum.core.hypothesis_history import JUDGMENTS
from bioquorum.models import ModelClient
from bioquorum.provenance.bundle_credentials import check_recordable_json
from bioquorum.storage import programs
from bioquorum.tools import ToolContext, ToolResult, ToolSpec


class SuggestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1200)
    cutoff: str = Field(min_length=1, max_length=80)
    evidence_ids: list[str] = Field(min_length=1, max_length=40)
    hypothesis_id: str | None = None
    prior_revision: str | None = None

    @model_validator(mode="after")
    def paired(self) -> Self:
        if bool(self.hypothesis_id) != bool(self.prior_revision):
            raise ValueError("A revision needs both the series and previous revision")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("Select distinct evidence items")
        return self


class _Command(SuggestRequest):
    program_id: str


def _previous_calls(controls: ResearchControls, command: _Command, first_cutoff: str):
    """Associate calls with the frozen first decision, including drafts before confirmation."""
    ids = {}
    same = set()
    for item in controls.store.read(None, types=["tool_call_requested"]):
        args = item.payload["args"]
        if (
            item.payload["tool"] != "suggest_hypotheses"
            or args.get("program_id") != command.program_id
            or args.get("question") != command.question
        ):
            continue
        if args == command.model_dump():
            same.add(item.payload["call_id"])
        if (not args.get("hypothesis_id") and args.get("cutoff") == first_cutoff) or (
            command.hypothesis_id and command.hypothesis_id == args.get("hypothesis_id")
        ):
            ids[item.id] = item.payload["call_id"]
    for item in controls.store.read(None, types=["tool_call_finished"], newest_first=True):
        payload = ev.ToolCallFinished.model_validate(item.payload)
        if payload.call_id in same and not payload.result.is_error:
            return json.loads(payload.result.text()), []
    stream = controls.store.read(
        controls.ws.project_id,
        types=["model_call_started", "model_call_finished", "model_call_failed"],
    )
    started = {
        item.payload["call_id"]: item
        for item in stream
        if item.type == "model_call_started" and item.causation_id in ids
    }
    finished = {
        item.payload["call_id"]: item for item in stream if item.type == "model_call_finished"
    }
    failed = {item.payload["call_id"] for item in stream if item.type == "model_call_failed"}
    if set(started) - finished.keys() - failed:
        raise ValueError(
            "A prior model call has an unconfirmed outcome; reconcile it before retrying"
        )
    return None, [finished.get(call_id) for call_id in started]


def _check_budget(limits: Budget, client: ModelClient, model: str, previous: list[ev.Event | None]):
    if limits.usd is None and limits.tokens is None:
        return
    rates = client.prices.get(model)
    window = client.router.config.context_windows.get(model)
    if limits.usd is not None:
        if rates is None:
            raise ValueError("Cannot verify the suggestion cost ceiling without model prices")
        if any(item is None or not item.payload["cost_known"] for item in previous):
            raise ValueError("A prior suggestion has unknown cost")
        spent = sum(item.payload["cost_usd"] for item in previous if item is not None)
        if any(rates) and not window:
            raise ValueError("Declare the full model context window to bound the next call")
        ceiling = (
            (window or 0) * rates[0] + (client.max_output_tokens or 0) * rates[1]
        ) / 1_000_000
        if spent >= limits.usd or spent + ceiling > limits.usd:
            raise ValueError("The hypothesis cost budget cannot cover another call")
    if limits.tokens is not None:
        if not window or any(
            item is None or not (item.payload["input_tokens"] or item.payload["output_tokens"])
            for item in previous
        ):
            raise ValueError(
                "Cannot bound tokens without prior usage and a declared model context window"
            )
        used = sum(
            item.payload["input_tokens"] + item.payload["output_tokens"]
            for item in previous
            if item is not None
        )
        if used + window + (client.max_output_tokens or 0) > limits.tokens:
            raise ValueError("The hypothesis token budget cannot cover another call")


async def suggest(controls: ResearchControls, pid: str, edit: SuggestRequest) -> dict:
    async with AsyncFileLock(controls.ws.state_dir / "hypothesis-assistance.lock"):
        return await _suggest(controls, pid, edit)


async def _suggest(controls: ResearchControls, pid: str, edit: SuggestRequest) -> dict:
    options = controls.ws.agent_options()
    if not options.hypothesis_assistance:
        raise ValueError("Hypothesis model assistance is disabled")
    if programs.show(controls.store.db, controls.ws.project_id, pid)["status"] != "active":
        raise ValueError("An active research line is required")
    check_recordable_json(edit.model_dump())
    frozen = hypotheses.index(controls, pid, cutoff=edit.cutoff)
    choices = {row["id"]: row for row in frozen["evidence"]}
    if not set(edit.evidence_ids) <= choices.keys():
        raise ValueError("Selected evidence is unavailable at this cutoff")
    selected = {key: choices[key] for key in edit.evidence_ids}
    first_cutoff = edit.cutoff
    prior = None
    prior_keys: set[str] = set()
    if edit.hypothesis_id:
        series = next(
            (
                row
                for row in hypotheses.index(controls, pid)["records"]
                if row["id"] == edit.hypothesis_id
            ),
            None,
        )
        if not series or series["history"][-1]["id"] != edit.prior_revision:
            raise ValueError("Refresh the prior ranking before requesting a revision")
        first_cutoff = series["history"][0]["cutoff"]
        prev = series["history"][-1]
        if prev["stop_reason"] or prev["round"] >= prev["max_rounds"]:
            raise ValueError("This ranking reached a stopping condition")
        if edit.question != prev["question"]:
            raise ValueError("Keep the decision question fixed when revising")
        if any(r["type"] in JUDGMENTS for r in selected.values()):
            raise ValueError("Reveal a new observation, source or material revision")
        previously_visible = hypotheses.index(controls, pid, cutoff=prev["id"])
        if {row["id"] for row in previously_visible["evidence"]}.intersection(edit.evidence_ids):
            raise ValueError("Select observations introduced after the prior cutoff")
        if not {row["id"] for row in prev["evidence"]} <= choices.keys():
            raise ValueError("The revision cutoff precedes the prior observations")
        selected.update({row["id"]: row for row in prev["evidence"]})
        prior = {key: prev[key] for key in ("question", "hypotheses", "reason", "next_observation")}
        prior_keys = {item["key"] for item in prev["hypotheses"]}

    packet = messages(edit.question, list(selected.values()), prior)
    if sum(len(msg.text().encode()) for msg in packet) > 96 * 1024:
        raise ValueError("Choose a smaller evidence packet for a model suggestion")
    ws = controls.ws
    client = controls.make_client(ws, controls.store)

    command = _Command(**edit.model_dump(), program_id=pid)
    cached, previous = _previous_calls(controls, command, first_cutoff)
    if cached:
        return cached

    async def run(args: _Command, ctx: ToolContext[None]) -> ToolResult:
        classification = controls.store.effective_classification(
            ws.classification, None, ws.project_id
        )
        route = client.router.resolve(ModelRole.WORKER, classification)
        pinned = client.single_request(str(route.spec), classification, output_tokens=1800)
        _check_budget(options.budget, pinned, str(route.spec), previous)
        async with asyncio.timeout(min(options.budget.seconds or 120, 120)):
            response = await pinned.complete(
                ModelRole.WORKER,
                packet,
                session_id=ws.project_id,
                project_id=ws.project_id,
                classification=classification,
                causation_id=ctx.requested_event_id,
            )
        draft = check_suggestion(response.message.text(), set(selected), prior_keys)
        result = {
            "suggestion": draft.model_dump(mode="json"),
            "suggestion_call_id": ctx.call_id,
            "model": str(response.route.spec),
            "model_call_id": response.model_call_id,
        }
        check_recordable_json(result)
        return ToolResult.text(json.dumps(result, ensure_ascii=False))

    tool = ToolSpec[None](
        "suggest_hypotheses",
        "Request a model draft for a frozen evidence packet.",
        run,
        PermissionClass.WRITE_FS,
        args_model=_Command,
    )
    return json.loads(await invoke_project(controls, tool, command.model_dump()))
