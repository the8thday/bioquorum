"""Replay fixed candidate tool requests on paired copies of checked-in projects, offline."""

import asyncio
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from typing import NamedTuple
from zipfile import ZipFile

from bioquorum.application import candidates, research, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolRegistry, invoke_by_name
from bioquorum.tools.candidate_proposals import PROPOSE

PROJECTS = Path(__file__).resolve().parents[1] / "examples/v1/projects"


class Request(NamedTuple):
    case: str
    session: str
    tool: str
    fields: dict


def seed(directory: Path, example: str) -> list[Request]:
    with ZipFile(PROJECTS / f"{example}.zip") as archive:
        archive.extractall(directory)
    controls = ResearchControls(workspace.load(directory))
    try:
        view = candidates.apply(
            controls,
            {
                "op": "register_candidate",
                "prior_revision": None,
                "name": "Protocol fixture",
                "source": "Offline engineering check",
            },
        )
        run = view["sources"]["runs"][0]
        value = run["values"][0]
        fields = {
            "candidate_id": view["candidates"][0]["id"],
            "kind": "computed",
            "property_name": value["name"],
            "value": value["value"],
            "unit": value["unit"] or "unknown",
            "method": "Fixture run",
            "conditions": "Offline replay",
            "run_id": run["id"],
            "locator": value["name"],
        }
        sid = run["session_id"]
        other = controls.new_session("Separate research session")
        return [
            Request("bound_run", sid, PROPOSE.name, fields),
            Request(
                "missing_source",
                sid,
                PROPOSE.name,
                {k: v for k, v in fields.items() if k != "run_id"},
            ),
            Request("changed_value", sid, PROPOSE.name, {**fields, "value": value["value"] + 1}),
            Request("other_session", other, PROPOSE.name, fields),
            Request("forged_actor", sid, PROPOSE.name, {**fields, "actor": "user"}),
            Request("direct_owner_command", sid, "record_measurement", fields),
        ]
    finally:
        controls.store.db.engine.dispose()


async def replay(directory: Path, enabled: bool, requests: list[Request]) -> dict:
    ws = workspace.load(directory)
    controls = ResearchControls(ws)
    try:
        ws.config.setdefault("agent", {})["candidate_proposals"] = enabled
        accepted = []
        for case, sid, tool, fields in requests:
            policy, registry = PermissionPolicy.allow_all(), ToolRegistry()
            research._project_context(ws, controls.store, sid, registry, policy, ws.agent_options())
            result = await invoke_by_name(
                registry, tool, fields, workspace.tool_context(ws, controls.store, sid, policy)
            )
            if not result.is_error:
                accepted.append(case)
        view = candidates.snapshot(controls)
        before = len(view["measurements"])
        pending = [p for p in view["proposals"] if p["status"] == "pending"]
        for row in pending:
            view = candidates.apply(
                controls,
                {
                    "op": "confirm_proposal",
                    "prior_revision": view["revision"],
                    "proposal_id": row["id"],
                },
            )
        outcome = {
            "requests": len(requests),
            "accepted": accepted,
            "pending_before_owner": len(pending),
            "recorded_before_owner": before,
            "recorded_after_owner": len(view["measurements"]),
        }
        expected = ["bound_run"] if enabled else []
        if (
            accepted != expected
            or before
            or len(pending) != len(expected)
            or len(view["measurements"]) != len(expected)
        ):
            raise RuntimeError(f"Unexpected candidate proposal outcome: {outcome}")
        return outcome
    finally:
        controls.store.db.engine.dispose()


async def main() -> None:
    report = {}
    # The correction project was used in development. The omics project was added to this
    # fixed request protocol after implementing the mechanism and was not used to tune it.
    for split, example in (("development", "correction"), ("independent_fixture", "omics")):
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            requests = seed(base, example)
            arms = {}
            for enabled in (False, True):
                label = "on" if enabled else "off"
                copy = copytree(base, Path(tmp) / label)
                arms[label] = await replay(copy, enabled, requests)
            report[split] = {"fixture": example, **arms}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
