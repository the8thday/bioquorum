"""HTTP boundaries for claim-bound method comparisons."""

import httpx2
import pytest
from tests.e2e.comparison_fixture import comparison_fixture

from bioquorum.server.app import create_app


@pytest.mark.anyio
async def test_compare_from_bound_claim_and_reopen_after_archive(tmp_path):
    controls, sid, cid, rid, code = comparison_fixture(tmp_path)
    other = controls.new_session("Other")
    spec = {
        "claim_id": cid,
        "run_id": rid,
        "metric": "effect",
        "unit": "counts",
        "analysis_unit": "donor",
        "baseline_method": "Four-count cutoff",
        "direction": "above",
        "threshold": 2,
        "variants": [
            {
                "label": "Stricter filter",
                "parameter": "cutoff",
                "baseline": 4,
                "alternative": 5,
                "rationale": "Sensitivity to low counts",
            }
        ],
        "author": "Researcher",
        "origin": "backfilled",
        "untested": ["Alternative normalization"],
    }
    host = "127.0.0.1:8181"
    origin = f"http://{host}"
    path = f"/api/sessions/{sid}/comparisons"
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(controls, host)),
        base_url=origin,
        headers={"Origin": origin},
    ) as client:
        assert (await client.get(path)).json() == {"comparisons": []}
        saved = await client.post(path, json=spec)
        assert saved.status_code == 201, saved.text
        rec = saved.json()
        entry = path + "/" + rec["comparison_id"]
        assert rec["spec"]["claim_id"] == cid
        assert (await client.get(path)).json()["comparisons"][0]["comparison_id"] == rec[
            "comparison_id"
        ]
        assert (await client.get(entry)).json() == rec
        assert (await client.get(entry.replace(sid, other))).status_code == 404
        assert (await client.get(entry + "/runs/" + rid)).json()["code"] == code
        assert (await client.get(entry + "/runs/unknown")).status_code == 404
        completed = await client.post(entry + "/execute", json={})
        assert completed.status_code == 200
        rec = completed.json()
        alternate = rec["rows"][-1]
        assert alternate["status"] == "stable", alternate
        recorded = await client.get(entry + "/runs/" + alternate["run_id"])
        assert "cutoff = 5" in recorded.json()["code"]
        assert (await client.post(f"/api/sessions/{sid}/archive", json={})).is_success
        download = await client.get(entry + "/export")
        assert download.json() == rec
        assert "attachment;" in download.headers["content-disposition"]
        html = await client.get(entry + "/export?format=html")
        assert html.status_code == 200 and ".html" in html.headers["content-disposition"]
        assert "Stricter filter" in html.text
        assert download.headers["cache-control"] == "no-store"
        assert (await client.post(path, json=spec)).status_code == 409
        assert (await client.post(entry + "/execute", json={})).status_code == 409


@pytest.mark.anyio
async def test_multilingual_comparison_command_accepts_full_sized_frozen_choices(tmp_path):
    controls, sid, claim, run, _ = comparison_fixture(tmp_path)
    origin = "http://127.0.0.1:8181"
    explanation = "这是事前登记的供者配对比较依据" * 30
    spec = dict(
        claim_id=claim,
        run_id=run,
        metric="effect",
        unit="counts",
        analysis_unit="供者",
        baseline_method="原始方法",
        direction="above",
        threshold=2,
        author="研究者",
        origin="prospective",
        variants=[
            dict(
                label=f"变体 {i}",
                parameter="cutoff",
                baseline=4,
                alternative=5 + i,
                rationale=explanation,
            )
            for i in range(16)
        ],
        untested=[f"{i} {explanation}" for i in range(32)],
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(controls, "127.0.0.1:8181")),
        base_url=origin,
        headers={"Origin": origin},
    ) as client:
        path = f"/api/sessions/{sid}/comparisons"
        saved = await client.post(path, json=spec)
        assert saved.status_code == 201, saved.text
        assert saved.json()["spec"]["untested"] == spec["untested"]
        too_large = await client.post(
            path, content=b" " * (512 * 1024 + 1), headers={"Content-Type": "application/json"}
        )
        assert too_large.status_code == 400 and "exceeds" in too_large.text
