"""Compute external measurement grades from verified source records and current dependencies."""

from sqlalchemy import select
from sqlalchemy.engine import Connection

from bioquorum.core.measured import normalized_method
from bioquorum.storage import db
from bioquorum.storage.measured_lineage import run_lineage


def attribution_basis(row: dict) -> list:
    return [
        row.get(key)
        for key in (
            "candidate_id",
            "construct_id",
            "batch_id",
            "property_name",
            "assignment_revision",
        )
    ]


def describe_evidence(
    conn: Connection, project_id: str, grouped: dict[str, list[dict]], *, as_of: str | None = None
) -> None:
    """Enrich the read transaction. Old reports acquire conservative grades on first open."""
    measurements = {r["id"]: r for r in grouped["measurements"]}
    if not measurements:
        return
    aliases = {r["id"]: r.get("merged_into") for r in grouped["candidates"]}

    def resolved(owner: str) -> str:
        while dest := aliases[owner]:
            owner = dest
        return owner

    table = db.material_versions
    materials = list(
        conn.execute(
            select(table.c.id, table.c.hash, table.c.status).where(table.c.project_id == project_id)
        )
    )
    states = {r.id: r.status for r in materials}
    constructs = {r["id"]: r.get("material_version_id") for r in grouped["constructs"]}
    batches = {r["id"]: r["material_version_id"] for r in grouped["batches"]}
    run_deps = {
        k: {link["run_id"] for link in m.get("recalculations", [])} for k, m in measurements.items()
    }
    for mid, row in measurements.items():
        if row.get("run_id"):
            run_deps[mid].add(row["run_id"])
    graphs = run_lineage(conn, project_id, set().union(*run_deps.values()), as_of=as_of)
    origins = {rid: g.origins["runs"].get(rid, set()) for rid, g in graphs.items()}
    base = {}
    deps = {}
    for mid, row in measurements.items():
        row.setdefault("attribution_status", "confirmed")
        row["normalized_method"] = normalized_method(row["method"])
        ids = {
            row.get("material_version_id"),
            constructs.get(row["construct_id"]),
            batches.get(row["batch_id"]),
        }
        ids.discard(None)
        if run_id := row.get("run_id"):
            ids.update(origins.get(run_id, ()))
        base[mid] = ids
        raw = {r["raw_material_version_id"] for r in row.get("recalculations", [])}
        deps[mid] = ids | raw
        for rid in run_deps[mid]:
            deps[mid].update(origins.get(rid, ()))
    for mid, row in measurements.items():
        grade = None
        if row["kind"] == "measured" and row.get("run_id") is None:
            grade = "sourced" if row.get("mode") in {"table", "pdf"} else "unsourced"
        all_deps = set(deps[mid])
        all_runs = set(run_deps[mid])
        basis = attribution_basis(row)
        active = (
            grade == "sourced"
            and row["attribution_status"] != "excluded"
            and all(states.get(i) == "active" for i in base[mid])
        )
        for link in row.get("recalculations", []):
            if (
                active
                and link["matched"]
                and link.get("reduction")
                and link["basis"] == basis
                and all(
                    states.get(i) == "active"
                    for i in (
                        origins.get(link["run_id"], set()) | {link["raw_material_version_id"]}
                    )
                )
            ):
                grade = "recomputable"
        invalid = []
        for link in row.get("agreements", []):
            peer = measurements[link["other_measurement_id"]]
            peer_id = peer["id"]
            if not link["matched"]:
                continue
            all_deps.update(deps[peer_id])
            all_runs.update(run_deps[peer_id])
            if (
                resolved(peer["candidate_id"]) != resolved(row["candidate_id"])
                or link["basis"] != basis
                or link["other_basis"] != attribution_basis(peer)
                or peer["attribution_status"] == "excluded"
                or row["attribution_status"] == "excluded"
                or (set(run_deps[mid]) & set(run_deps[peer_id]))
                or {r["raw_hash"] for r in row.get("recalculations", [])}
                & {r["raw_hash"] for r in peer.get("recalculations", [])}
            ):
                invalid.append("Independent measurement requires a new check: " + peer_id)
            elif active and all(states.get(i) == "active" for i in deps[mid] | deps[peer_id]):
                grade = "independently_concordant"
        row["evidence_grade"] = grade
        row["dependency_material_ids"] = sorted(all_deps)
        row["dependency_run_ids"] = sorted(all_runs)
        unavailable = [
            f"Material {i}: {states.get(i, 'unavailable')}"
            for i in sorted(all_deps)
            if states.get(i) != "active"
        ]
        # A stale agreement can be checked again if the underlying materials are current.
        row["can_check_evidence"] = active and not unavailable
        row["review_reasons"] = unavailable + invalid
        row["needs_review"] = bool(row["review_reasons"])
        row["ambiguous_inputs"] = [
            a
            for rid in sorted(all_runs)
            if rid in graphs
            for a in graphs[rid].ambiguous_inputs
            if a["run_id"] == rid
        ]
