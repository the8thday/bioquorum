"""Compare deterministic sequence checks with the frozen model response, entirely offline."""

import asyncio
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from bioquorum.application import workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import PermissionClass, PermissionScope
from bioquorum.core.hashing import sha256_bytes
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolContext, invoke

FIXTURES = Path(__file__).parent / "assets/v1.6-antibody"
FILES = {"prompt.txt", "cases.json", "expected.json", "model-output.json"}
SITES = ("deamidation", "isomerization", "oxidation", "n_glycosylation", "unpaired_cysteine")
STATUSES = ("numbering", "consistency")
COLUMNS = ("cdr", *SITES, *STATUSES)


def _unique(pairs: list[tuple]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate case or column in frozen JSON")
    return fields


def _frozen(root: Path, required: set[str]) -> dict[str, bytes]:
    """Read only the files covered by the complete frozen manifest."""
    data = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if name not in required or name in data:
            raise ValueError(f"Unexpected manifest entry: {name}")
        data[name] = (root / name).read_bytes()
        if sha256_bytes(data[name]) != digest:
            raise ValueError(f"Frozen fixture changed: {name}")
    if data.keys() != required:
        raise ValueError("Incomplete frozen manifest")
    return data


def load_fixtures(root: Path) -> tuple[dict, dict, dict]:
    data = _frozen(root, FILES)
    cases = json.loads(data["cases.json"], object_pairs_hook=_unique)
    gold = json.loads(data["expected.json"], object_pairs_hook=_unique)
    model = json.loads(data["model-output.json"], object_pairs_hook=_unique)
    if not isinstance(cases, list) or not isinstance(gold, dict) or not isinstance(model, dict):
        raise ValueError("Expected a case list and answers keyed by case ID")
    inputs = {}
    for case in cases:
        if not isinstance(case, dict) or case.keys() != {"id", "scheme", "chains", "records"}:
            raise ValueError("Unexpected input columns")
        key = case.pop("id")
        if not isinstance(key, str) or not key or key in inputs:
            raise ValueError("Invalid or duplicate case ID")
        inputs[key] = case
    if len(inputs) != 8 or inputs.keys() != gold.keys() or inputs.keys() != model.keys():
        raise ValueError("The eight case IDs must agree across all three files")
    return inputs, gold, model


def _tokens(row: dict, field: str) -> Counter[str]:
    value = row[field]
    if field in STATUSES:
        if value not in ("checked", "flagged", "not_checked", "partial"):
            raise ValueError(f"Invalid status for {field}")
        return Counter([value])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"Expected a list of calls for {field}")
    return Counter(value)


def score(expected: dict, actual: dict) -> dict:
    """Match within each case. Duplicate predictions cost extra calls, never extra hits."""
    if expected.keys() != actual.keys():
        raise ValueError("Case IDs do not match")
    counts = {field: {"tp": 0, "fn": 0, "fp": 0} for field in COLUMNS}
    differences = {}
    for key, target in expected.items():
        answer = actual[key]
        for row in (target, answer):
            if not isinstance(row, dict) or row.keys() != set(COLUMNS):
                raise ValueError(f"Unexpected answer columns for case {key}")
        for field, totals in counts.items():
            gold, observed = _tokens(target, field), _tokens(answer, field)
            missed, extra = gold - observed, observed - gold
            totals["tp"] += (gold & observed).total()
            totals["fn"] += missed.total()
            totals["fp"] += extra.total()
            if missed or extra:
                differences.setdefault(key, {})[field] = {
                    "missed": sorted(missed.elements()),
                    "extra": sorted(extra.elements()),
                }
    return {"counts": counts, "differences": differences}


def _calls(report: dict) -> dict:
    calls = {field: report["checks"][field]["status"] for field in STATUSES}
    calls["cdr"] = [
        f"{domain['chain']}:{cdr['name']}:{cdr['start']}-{cdr['end']}"
        for domain in report["domains"]
        for cdr in domain["cdrs"]
    ]
    calls.update({field: [] for field in SITES})
    for site in report["sites"]:
        if site["kind"] not in SITES:
            raise ValueError("Unknown sequence flag")
        calls[site["kind"]].append(f"{site['chain']}:{site['position']}")
    return calls


def score_panel(reference: dict, calls: dict) -> dict:
    """Score each full-chain CDR interval exactly, distinguishing wrong calls and abstentions."""
    if calls.keys() != reference.keys():
        raise ValueError("Incomplete public panel")
    stats = {"expected": 0, "matched": 0, "wrong": 0, "not_checked": 0}
    differences = []
    for name, chain in reference.items():
        if calls[name].keys() != chain["cdr"].keys():
            raise ValueError("Incomplete panel schemes")
        for scheme, bounds in chain["cdr"].items():
            answer = calls[name][scheme]
            if not isinstance(answer, list) or len(answer) not in (0, 3):
                raise ValueError("Expected three CDR intervals or an abstention")
            for i, expected in enumerate(bounds):
                actual = answer[i] if answer else None
                stats["expected"] += 1
                if actual == expected:
                    stats["matched"] += 1
                else:
                    stats["wrong" if answer else "not_checked"] += 1
                    differences.append(
                        dict(chain=name, scheme=scheme, cdr=i + 1, expected=expected, actual=actual)
                    )
    return {**stats, "differences": differences}


async def _panel(ctx: ToolContext) -> dict:
    from bioquorum.tools.antibody import CHECK_SEQUENCES

    files = _frozen(
        FIXTURES / "panel",
        {"development.json", "heldout.json", "blind.txt", "model.json", "anarcii.json"},
    )
    result = {}
    for split in ("development", "heldout"):
        reference = json.loads(files[split + ".json"], object_pairs_hook=_unique)
        sequences = {k: r["sequence"] for k, r in reference.items()}
        calls = {}
        for scheme in ("IMGT", "Kabat", "Chothia"):
            args = {"scheme": scheme, "chains": sequences}
            response = await invoke(CHECK_SEQUENCES, args, ctx)
            if response.is_error:
                raise RuntimeError(response.text())
            report = json.loads(response.text())
            domains = {d["chain"]: d["cdrs"] for d in report["domains"]}
            for name in reference:
                calls.setdefault(name, {})[scheme] = [
                    [r["start"], r["end"]] for r in domains.get(name, [])
                ]
        result[split] = {"deterministic": score_panel(reference, calls)}
        if split == "heldout":
            blind = json.loads(
                files["blind.txt"].decode().split("\n", 1)[1], object_pairs_hook=_unique
            )
            if sequences != blind:
                raise ValueError("The model and tool must see identical held-out sequences")
            model = json.loads(files["model.json"], object_pairs_hook=_unique)
            result[split]["model"] = score_panel(reference, model)
            # The secondary reference was collected after scoring. Never overwrite the first.
            cross = json.loads(files["anarcii.json"], object_pairs_hook=_unique)
            secondary = {name: {"cdr": intervals} for name, intervals in cross.items()}
            result[split]["anarcii"] = {
                "reference_disagreements": score_panel(reference, cross)["differences"],
                "deterministic": score_panel(secondary, calls),
                "model": score_panel(secondary, model),
            }
    return result


async def evaluate() -> dict:
    from bioquorum.tools.antibody import CHECK_SEQUENCES

    inputs, expected, model = load_fixtures(FIXTURES)
    result = {"model_calls": 0, "cases": {}, "model": score(expected, model)}
    actual = {}
    with TemporaryDirectory() as tmp:
        controls = ResearchControls(workspace.init_project(Path(tmp)))
        try:
            sid = controls.new_session("Offline antibody checks")
            policy = PermissionPolicy()
            policy.grant(
                PermissionClass.EXECUTE,
                CHECK_SEQUENCES.name,
                PermissionScope.SESSION,
                session_id=sid,
            )
            ctx = ToolContext(
                store=controls.store,
                session_id=sid,
                permissions=policy,
                workdir=controls.ws.root,
                project_id=controls.ws.project_id,
            )
            for key, args in inputs.items():
                part = await invoke(CHECK_SEQUENCES, args, ctx)
                if part.is_error:
                    raise RuntimeError(f"Case {key} failed: {part.text()}")
                report = json.loads(part.text())
                if report["scheme"] != args["scheme"]:
                    raise ValueError(f"Wrong numbering scheme in case {key}")
                result["cases"][key] = {
                    "scheme": report["scheme"],
                    **{k: v["status"] for k, v in report["checks"].items()},
                }
                if result.setdefault("ruleset", report["ruleset"]) != report["ruleset"]:
                    raise ValueError("Inconsistent sequence rule sets")
                actual[key] = _calls(report)
            result["panel"] = await _panel(ctx)
        finally:
            controls.store.db.engine.dispose()
    result["deterministic"] = score(expected, actual)
    return result


if __name__ == "__main__":
    print(json.dumps(asyncio.run(evaluate()), sort_keys=True, separators=(",", ":")))
