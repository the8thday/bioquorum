"""Portable human-readable view of a method comparison, without active or remote content."""

from __future__ import annotations

import json
from html import escape
from typing import Any


def _text(value: Any) -> str:
    return "—" if value is None else escape(str(value))


def _json(value: Any) -> str:
    return escape(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def offline_html(entry: dict) -> str:
    spec, summary = entry["spec"], entry["summary"]
    operator = ">" if spec["direction"] == "above" else "<"
    rule = f"{spec['metric']} {operator} {spec['threshold']}"
    annotation = ""
    if spec.get("unit_annotation"):
        annotation = (
            f"<p>Researcher-supplied unit: {_text(spec['unit_annotation'])}. "
            f"Basis: {_text(spec['unit_basis'])}.</p>"
        )
    rows, evidence = [], []
    for row in entry["rows"]:
        arm = row["arm"]
        cells = [
            f'<a href="#arm-{arm}">{_text(row["label"])}</a>',
            _text(row["value"]),
            _text(row["status"]),
            _text(row["elapsed_s"]),
            _text(row["reason"]),
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        change = ""
        if arm:
            variant = spec["variants"][arm - 1]
            change = (
                f"<p>{_text(variant['parameter'])}: {_text(variant['baseline'])} → "
                f"{_text(variant['alternative'])}. {_text(variant['rationale'])}</p>"
            )
            if variant.get("discriminator"):
                change += (
                    f"<p>Membership / observability measure: {_text(variant['discriminator'])}</p>"
                )
        metadata = {k: v for k, v in row.items() if k != "code"}
        evidence.append(
            f'<section id="arm-{arm}"><h3>{_text(row["label"])}</h3>{change}'
            f"<details><summary>Recorded code</summary><pre>{_text(row.get('code'))}</pre></details>"
            f"<details><summary>Run evidence</summary><pre>{_json(metadata)}</pre></details></section>"
        )
    metadata = {k: v for k, v in entry.items() if k != "rows"}
    untested = ", ".join(spec["untested"]) or "None listed"
    prior = ", ".join(entry["prior_comparison_results"]) or "None recorded"
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>BioQuorum · Method comparison</title><style>
body{{max-width:65rem;margin:2rem auto;padding:0 1rem;font:1rem/1.5 system-ui,sans-serif;color:#183a36}}
h1,h2,h3{{line-height:1.25}} pre{{background:#f4f6f5;padding:.8rem;white-space:pre-wrap;overflow-wrap:anywhere}}
table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;padding:.4rem;border-bottom:1px solid #ccc}}
a{{color:#156958}}details{{margin:.5rem 0}}summary{{cursor:pointer}}.scroll{{overflow:auto}}
</style><main><h1>Method comparison</h1><p>{_text(entry["claim_text"])}</p>
<p>Decision rule: <strong>{_text(rule)}</strong>. Unit: {_text(spec["unit"])}.
Original value: {_text(entry["source_value"])}.</p>{annotation}
<p>Analysis unit: {_text(spec["analysis_unit"])}<br>Baseline: {_text(spec["baseline_method"])}</p>
<p>Plan recorded {_text(entry["created_at"])} by {_text(spec["author"])} ({_text(spec["origin"])}).
Earlier comparisons with results: {_text(prior)}.</p>
<h2>Results</h2><p>Planned variants: {_text(summary["planned_variants"])}.
Failed variants: {_text(summary["failed"])}. Additional runs: {_text(summary["extra_runs"])}.</p>
<div class="scroll"><table><thead><tr><th>Method</th><th>{_text(spec["metric"])}</th><th>Assessment</th>
<th>Seconds</th><th>Reason</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
<p>Untested choices: {_text(untested)}.</p><h2>Evidence by method</h2>{"".join(evidence)}
<details><summary>Frozen plan, source evidence and totals</summary><pre>{_json(metadata)}</pre></details>
</main></html>"""
