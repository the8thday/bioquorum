"""Private, crash-safe checkpoint and immutable reports for one frozen evaluation split."""

import json
import os
import secrets
import tempfile
from pathlib import Path

from bioquorum.core.hashing import canonical_json, sha256_bytes
from bioquorum.core.ids import new_id

LOCK = ".v1_3-evaluation.lock"
CHECKPOINT = "checkpoint.json"


def encoded(data: dict) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _publish(path: Path, data: bytes, *, replace: bool) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".bq-eval-", delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
            if os.name != "nt":
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            temp.unlink(missing_ok=True)


def write_report(path: Path, data: dict, *, resume: bool = False) -> None:
    content = encoded(data)
    if resume and path.exists():
        if path.read_bytes() != content:
            raise ValueError(f"Existing {path.name} differs from the frozen evaluation")
        return
    _publish(path, content, replace=False)


def save(out: Path, state: dict) -> None:
    body = {"sha256": sha256_bytes(canonical_json(state)), "state": state}
    _publish(out / CHECKPOINT, encoded(body), replace=True)


def load(out: Path) -> dict:
    try:
        wrapper = json.loads((out / CHECKPOINT).read_bytes())
        state = wrapper["state"]
        if state["version"] == 1 and wrapper["sha256"] == sha256_bytes(canonical_json(state)):
            return state
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise ValueError("Missing or invalid evaluation checkpoint")


def prepare(out: Path, cases: list[dict], header: dict, funding: dict, resume: bool) -> dict:
    if resume:
        state = load(out)
        if state["header"] != header or state["funding"] != funding:
            raise ValueError("Resume with the original split, mode, approved cap and pricing")
        return state
    if any(path.name != LOCK for path in out.iterdir()):
        raise ValueError("Use an empty output directory for a new run or explicitly resume")
    state = {"version": 1, "header": header, "funding": funding, "cases": []}
    for case in cases:
        order = ["single", "revision"]
        secrets.SystemRandom().shuffle(order)
        item = {
            "id": case["id"],
            "mapping": dict(zip(("A", "B"), order, strict=True)),
            "sessions": {arm: new_id() for arm in order},
            "calls": {arm: [] for arm in order},
        }
        for phase in ("initial", "reveal"):
            item[phase] = [
                {"id": new_id(), "label": row["id"], "text": row["text"]} for row in case[phase]
            ]
        state["cases"].append(item)
    save(out, state)
    return state
