"""Human-operated workbench controls for project model disclosure (ADR-065)."""

import httpx2
import pytest

from bioquorum.application import demo, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core.enums import Classification
from bioquorum.server.app import create_app

pytestmark = pytest.mark.anyio

HOST = "127.0.0.1:8181"
ORIGIN = f"http://{HOST}"
PATH = "/api/model-disclosures/lab"


async def test_workbench_disclosure_binds_the_displayed_scope_and_survives_reload(tmp_path):
    workspace.init_project(tmp_path, classification=Classification.CONFIDENTIAL)
    (tmp_path / "bioquorum.toml").write_text(
        '[providers.lab]\nkind = "openai-compatible"\n'
        'base_url = "https://models.lab.example/v1"\n'
        'allowed_classifications = ["confidential"]\n'
        '[roles]\nworker = "lab:research"\n'
    )
    controls = ResearchControls(workspace.load(tmp_path))
    transport = httpx2.ASGITransport(app=create_app(controls, HOST))
    async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as http:
        project = (await http.get("/api/sessions")).json()
        status = project["model_disclosures"]["lab"]
        assert status["endpoint_host"] == "models.lab.example"
        assert status["requires_consent"] and not status["granted"]
        body = {
            "action": "grant",
            "expected_host": status["endpoint_host"],
            "expected_classification": status["classification"],
            "prior_revision": status["revision"],
        }
        assert (await http.post(PATH, json=body)).status_code == 403
        http.headers["Origin"] = ORIGIN
        for invalid in (
            {"expected_host": "other.lab.example"},
            {"expected_classification": "internal"},
            {"actor": "agent"},
        ):
            assert (await http.post(PATH, json=body | invalid)).status_code in {400, 409}
        assert not (await http.get("/api/sessions")).json()["model_disclosures"]["lab"]["granted"]
        granted = await http.post(PATH, json=body)
        assert granted.status_code == 200
        assert granted.json()["granted"]
        assert granted.headers["cache-control"] == "no-store"

    reopened = ResearchControls(workspace.load(tmp_path))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(reopened, HOST)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    ) as http:
        state = (await http.get("/api/sessions")).json()["model_disclosures"]["lab"]
        assert state["grant_id"] == granted.json()["grant_id"]
        body["action"] = "revoke"
        assert (await http.post(PATH, json=body)).status_code in {400, 409}
        # Simulate reopening a project with the provider removed from the TOML configuration.
        (tmp_path / "bioquorum.toml").write_text("")
    removed = ResearchControls(workspace.load(tmp_path))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=create_app(removed, HOST)),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    ) as http:
        historical = (await http.get("/api/sessions")).json()["model_disclosures"]["lab"]
        assert not historical["configured"] and historical["can_revoke"]
        assert historical["endpoint_host"] == state["endpoint_host"]
        revoked = await http.post(PATH, json=body | {"prior_revision": historical["revision"]})
        assert revoked.status_code == 200 and not revoked.json()["granted"]
        assert "lab" not in (await http.get("/api/sessions")).json()["model_disclosures"]


async def test_example_has_no_model_disclosure_controls(tmp_path):
    app = create_app(demo.make_demo(tmp_path), HOST)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as http:
        assert (await http.get("/api/sessions")).json()["model_disclosures"] == {}
        assert (await http.post(PATH, json={})).status_code == 404
