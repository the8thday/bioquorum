"""Replay a frozen model extraction through the real report tool and score both splits."""

import argparse
import asyncio
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from bioquorum.application import (
    artifacts,
    candidates,
    materials,
    measured,
    programs,
    research,
    workspace,
)
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification
from bioquorum.core.hashing import sha256_bytes
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolRegistry, invoke_by_name
from bioquorum.tools.measured_import import PROPOSE_PDF

FIXTURES = Path(__file__).parent / "assets/v1.6-measured"
SPLITS = {
    "development": ("dev-binding", "dev-yield"),
    "heldout": ("holdout-dilution", "holdout-release"),
}
KEY = ("value", "unit", "page")
ATTRIBUTED_KEY = (*KEY, "candidate", "property_name", "method")


def score(expected: list[dict], actual: list[dict], fields: tuple) -> dict:
    def counts(rows):
        return Counter(tuple(row.get(k) for k in fields) for row in rows)

    matched = (counts(expected) & counts(actual)).total()
    return {"matched": matched, "returned": len(actual), "expected": len(expected)}


async def evaluate_report(root: Path, stem: str, outputs: list[dict], expected: list[dict]) -> dict:
    controls = ResearchControls(workspace.init_project(root, classification=Classification.PUBLIC))
    try:
        pid = (await programs.create(controls, "Synthetic report evaluation"))["id"]
        sid = await programs.new_session(controls, pid, "Read the registered report")
        path = FIXTURES / f"{stem}.pdf"

        async def chunks():
            yield path.read_bytes()

        file = await artifacts.upload(controls, sid, path.name, Classification.PUBLIC, chunks())
        version = await materials.register(controls, pid, file["id"], "vendor_delivery", "Fixture")
        named = {}
        revision = None
        names = ("Clone A7", "Clone B2") if stem.startswith("dev-") else ("Cinder", "Reed")
        for name in names:
            view = candidates.apply(
                controls,
                {
                    "op": "register_candidate",
                    "name": name,
                    "source": "Project roster",
                    "prior_revision": revision,
                },
            )
            revision = view["revision"]
            named[name] = next(r["id"] for r in view["candidates"] if r["name"] == name)
        proposed = [
            {
                **{k: v for k, v in row.items() if k != "candidate"},
                "candidate_id": named.get(row.get("candidate"), "unknown"),
            }
            for row in outputs
        ]
        args = {"material_version_id": version["id"], "rows": proposed}
        outcomes = {}
        for enabled in (False, True):
            registry, policy = ToolRegistry(), PermissionPolicy.allow_all()
            controls.ws.config["agent"]["pdf_measurement_proposals"] = enabled
            research._project_context(
                controls.ws, controls.store, sid, registry, policy, controls.ws.agent_options()
            )
            if (PROPOSE_PDF.name in registry) != enabled:
                raise RuntimeError("Unexpected PDF proposal tool availability")
            ctx = workspace.tool_context(controls.ws, controls.store, sid, policy)
            result = await invoke_by_name(registry, PROPOSE_PDF.name, args, ctx)
            saved = candidates.snapshot(controls)["measurements"]
            if enabled and result.is_error:
                raise RuntimeError(result.text())
            if not enabled and (saved or not result.is_error):
                raise RuntimeError("A disabled proposal tool changed the ledger")
            reverse = {cid: name for name, cid in named.items()}
            observed = [{**row, "candidate": reverse.get(row["candidate_id"])} for row in saved]
            if any(
                row["evidence_grade"] != "sourced" or row["attribution_status"] != "pending"
                for row in saved
            ):
                raise RuntimeError("Unreviewed PDF rows must retain their pending attribution")
            outcomes["on" if enabled else "off"] = {
                "extraction": score(expected, observed, KEY),
                "attribution": score(expected, observed, ATTRIBUTED_KEY),
                "rejections": json.loads(result.text()).get("rejected", []) if enabled else [],
            }
        return {
            "raw_extraction": score(expected, outputs, KEY),
            "raw_attribution": score(expected, outputs, ATTRIBUTED_KEY),
            **outcomes,
        }
    finally:
        controls.store.db.engine.dispose()


async def evaluate_table(root: Path, protocol: dict) -> dict:
    controls = ResearchControls(workspace.init_project(root, classification=Classification.PUBLIC))
    try:
        pid = (await programs.create(controls, "Structured report"))["id"]
        sid = await programs.new_session(controls, pid, "Registered delivery")
        path = FIXTURES / protocol["file"]

        async def chunks():
            yield path.read_bytes()

        file = await artifacts.upload(controls, sid, path.name, Classification.PUBLIC, chunks())
        version = await materials.register(controls, pid, file["id"], "vendor_delivery", "Fixture")
        names = {}
        revision = None
        for name in dict.fromkeys(r[0] for r in protocol["gold"]):
            view = candidates.apply(
                controls,
                {
                    "op": "register_candidate",
                    "name": name,
                    "source": "Screen",
                    "prior_revision": revision,
                },
            )
            revision = view["revision"]
            names.update({r["id"]: r["name"] for r in view["candidates"]})
        mapping = await measured.execute(
            controls,
            {
                "op": "confirm_mapping",
                "template": path.stem,
                "version": 1,
                "prior_revision": revision,
                **{k: protocol[k] for k in ("sheet", "columns", "defaults")},
            },
        )
        record = await measured.execute(
            controls,
            {
                "op": "import_table",
                "material_version_id": version["id"],
                "mapping_version_id": mapping["result"]["mapping_id"],
                "prior_revision": mapping["snapshot"]["revision"],
            },
        )
        rows = record["snapshot"]["measurements"]
        observed = Counter(
            (
                names[row["candidate_id"]],
                row["value"],
                row["unit"],
                row["locator"],
                row["property_name"],
                row["method"],
            )
            for row in rows
        )
        sheet = protocol["sheet"] or "CSV"
        gold = Counter(
            (
                name,
                value,
                unit,
                f"{sheet}!{cell}",
                protocol["defaults"]["property"],
                protocol["defaults"]["method"],
            )
            for name, value, unit, cell in protocol["gold"]
        )
        return {
            "matched": (gold & observed).total(),
            "returned": len(rows),
            "expected": len(protocol["gold"]),
            "rejections": record["result"]["rejected"],
        }
    finally:
        controls.store.db.engine.dispose()


async def evaluate(proposals: Path) -> dict:
    for line in (
        (FIXTURES / "SHA256SUMS").read_text() + (FIXTURES / "TABLE_SUMS").read_text()
    ).splitlines():
        digest, name = line.split()
        if sha256_bytes((FIXTURES / name).read_bytes()) != digest:
            raise ValueError(f"Frozen fixture changed: {name}")
    gold = json.loads((FIXTURES / "expected.json").read_text())
    outputs = json.loads(proposals.read_text())
    if set(outputs) != set(gold):
        raise ValueError("Supply exactly one proposal list for every report")
    outcomes = {}
    tables = json.loads((FIXTURES / "table-protocol.json").read_text())
    with TemporaryDirectory() as tmp:
        for split, files in SPLITS.items():
            outcomes[split] = {
                "table": await evaluate_table(Path(tmp) / (split + "-table"), tables[split])
            }
            for f in files:
                outcomes[split][f] = await evaluate_report(Path(tmp) / f, f, outputs[f], gold[f])
    return outcomes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proposals", type=Path, default=FIXTURES / "model-output.json")
    print(json.dumps(asyncio.run(evaluate(parser.parse_args().proposals)), indent=2))
