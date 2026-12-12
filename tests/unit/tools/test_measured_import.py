"""Exercise report intake through the same local invocation boundary as the workbench."""

import json
import sys
from dataclasses import replace
from shutil import which

import pytest

from bioquorum.application import artifacts, candidates, materials, programs, research, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.application.project_tools import invoke_project
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor, Classification
from bioquorum.core.ids import new_id
from bioquorum.policy.permissions import PermissionPolicy
from bioquorum.tools import ToolRegistry, invoke
from bioquorum.tools.measured_import import (
    IMPORT_TABLE,
    PROPOSE_PDF,
    READ_PAGE,
    RECORD_SCAN,
    VERIFY_PDF,
)
from tests.unit.tools.test_measured_readers import text_pdf

pytestmark = pytest.mark.anyio


async def register(controls, program, sid, filename, contents):
    async def stream():
        yield contents

    uploaded = await artifacts.upload(controls, sid, filename, Classification.PUBLIC, stream())
    version = await materials.register(
        controls, program, uploaded["id"], "vendor_delivery", "Assay lab"
    )
    return version["id"]


async def setup(tmp_path):
    ws = workspace.init_project(tmp_path, classification=Classification.PUBLIC)
    controls = ResearchControls(ws)
    result = candidates.apply(
        controls,
        dict(
            op="register_candidate",
            prior_revision=None,
            name="Clone Seven",
            source="Assay register",
        ),
    )
    line = await programs.create(controls, "Assay results")
    sid = await programs.new_session(controls, line["id"], "Check report")
    return controls, result["candidates"][0]["id"], line["id"], sid


async def test_table_returns_per_cell_results_reuses_mapping_and_retries(tmp_path):
    controls, cid, pid, sid = await setup(tmp_path)
    vid = await register(
        controls,
        pid,
        sid,
        "results.csv",
        b"Name,KD,Unit\nClone Seven,2.40,nM\nUnknown,4,nM\nClone Seven,<8,nM\n",
    )
    view = candidates.snapshot(controls)
    mid = new_id()
    controls.store.append(
        ev.MeasuredMappingConfirmed(
            project_id=controls.ws.project_id,
            prior_revision=view["revision"],
            mapping_id=mid,
            template="Long form",
            version=1,
            columns={"candidate": "Name", "value": "KD", "unit": "Unit"},
            defaults={"property": "KD", "method": "SPR"},
        ),
        session_id=None,
        actor=Actor.USER,
    )
    args = dict(
        material_version_id=vid,
        mapping_version_id=mid,
        prior_revision=candidates.snapshot(controls)["revision"],
    )
    result = json.loads(await invoke_project(controls, IMPORT_TABLE, args))
    assert result["accepted"] == 1 and len(result["rejected"]) == 2
    assert result == json.loads(await invoke_project(controls, IMPORT_TABLE, args))
    (row,) = candidates.snapshot(controls)["measurements"]
    assert (row["candidate_id"], row["value"], row["unit"], row["locator"]) == (
        cid,
        2.4,
        "nM",
        "CSV!B2",
    )


@pytest.mark.skipif(
    not (sys.platform == "darwin" or which("pdftotext")), reason="needs local PDF reader"
)
async def test_pdf_intake_requires_verified_page_and_research_line_and_scan_textlessness(tmp_path):
    controls, cid, pid, sid = await setup(tmp_path)
    vid = await register(
        controls, pid, sid, "assay.pdf", text_pdf(["Clone Seven binding = 2.40 nM.", "Second page"])
    )
    row = dict(
        candidate_id=cid,
        property_name="KD",
        method="SPR",
        unit="nM",
        value=2.4,
        page=1,
        quote="Clone Seven binding = 2.40 nM.",
    )
    args = dict(
        material_version_id=vid,
        rows=[
            row,
            {**row, "page": 2},
            {**row, "value": 0.4},
            {k: v for k, v in row.items() if k != "page"},
            row,
        ],
    )
    ws = controls.ws
    for expected in [False, True]:
        ws.config["agent"]["pdf_measurement_proposals"] = expected
        reg, policy = ToolRegistry(), PermissionPolicy.allow_all()
        research._project_context(ws, controls.store, sid, reg, policy, ws.agent_options())
        assert (PROPOSE_PDF.name in reg) is expected and (READ_PAGE.name in reg) is expected
    ctx = workspace.tool_context(ws, controls.store, sid, policy)
    assert not (await invoke(READ_PAGE, dict(material_version_id=vid, page=1), ctx)).is_error
    assert (await invoke(PROPOSE_PDF, args, replace(ctx, verification_run=True))).is_error
    foreign = await programs.create(controls, "Other line")
    other = await programs.new_session(controls, foreign["id"], "Other")
    assert (
        await invoke(
            READ_PAGE, dict(material_version_id=vid, page=1), replace(ctx, session_id=other)
        )
    ).is_error
    result = await invoke(PROPOSE_PDF, args, ctx)
    assert not result.is_error, result.text()
    result = json.loads(result.text())
    assert result["accepted"] == 1 and len(result["rejected"]) == 4
    owner = {**args, "prior_revision": candidates.snapshot(controls)["revision"]}
    assert json.loads(await invoke_project(controls, VERIFY_PDF, owner)) == result
    scan = await register(controls, pid, sid, "scan.pdf", text_pdf([""]))
    manual = {k: v for k, v in row.items() if k not in ("page", "quote")}
    args = dict(material_version_id=scan, prior_revision=owner["prior_revision"], rows=[manual])
    assert json.loads(await invoke_project(controls, RECORD_SCAN, args))["accepted"] == 1
    with pytest.raises(ValueError):
        await invoke_project(
            controls,
            RECORD_SCAN,
            {
                **args,
                "material_version_id": vid,
                "prior_revision": candidates.snapshot(controls)["revision"],
            },
        )


async def test_import_keeps_original_identity_through_merge_and_split(tmp_path):
    controls, old, pid, sid = await setup(tmp_path)

    def edit(op, **fields):
        return candidates.apply(
            controls,
            {"prior_revision": candidates.snapshot(controls)["revision"], "op": op, **fields},
        )

    other = edit("register_candidate", name="Other clone", source="Index")["candidates"][-1]["id"]
    edit("add_alias", candidate_id=old, name="Vendor H", source="Register")
    for cid in (old, other):
        edit("add_alias", candidate_id=cid, name="Same name", source="Index")
    construct = edit("register_construct", candidate_id=old, format="Fab", chains={"H": "ASDF"})[
        "constructs"
    ][0]["id"]
    source = await register(controls, pid, sid, "batch.csv", b"Batch\nA\n")
    batch = edit(
        "register_batch",
        candidate_id=old,
        name="A",
        construct_id=construct,
        material_version_id=source,
    )["batches"][0]["id"]
    report = f"Ref,Reading,Lot\n{old},1,\nVendor H,2,\nSame name,3,\n{old},4,{batch}\nSame name,5,{batch}\n".encode()
    version = await register(controls, pid, sid, "results.csv", report)
    mid = new_id()
    controls.store.append(
        ev.MeasuredMappingConfirmed(
            project_id=controls.ws.project_id,
            prior_revision=candidates.snapshot(controls)["revision"],
            mapping_id=mid,
            template="History",
            version=1,
            columns={"candidate": "Ref", "batch": "Lot", "value": "Reading"},
            defaults={"method": "SPR", "unit": "nM", "property": "KD"},
        ),
        actor=Actor.USER,
        session_id=None,
    )
    merged = edit("merge", candidate_id=old, target_id=other, reason="Records associated")
    receipt = json.loads(
        await invoke_project(
            controls,
            IMPORT_TABLE,
            {
                "material_version_id": version,
                "mapping_version_id": mid,
                "prior_revision": merged["revision"],
            },
        )
    )
    assert receipt["accepted"] == 4 and len(receipt["rejected"]) == 1
    detail = candidates.detail(controls, old)
    assert detail["candidate"]["id"] == other
    assert {r["candidate_id"] for r in detail["measurements"]} == {old}
    edit("split", candidate_id=old, reason="Distinct clones")
    rows = candidates.detail(controls, old)["measurements"]
    assert {r["value"] for r in rows} == {1, 2, 4, 5}
    assert all(
        r["batch_id"] == batch and r["construct_id"] == construct for r in rows if r["value"] >= 4
    )
    assert not candidates.detail(controls, other)["measurements"]


@pytest.mark.skipif(
    not (sys.platform == "darwin" or which("pdftotext")), reason="needs local PDF reader"
)
async def test_model_quoted_measurement_stays_on_named_historical_id_after_split(tmp_path):
    controls, old, pid, sid = await setup(tmp_path)
    rev = candidates.snapshot(controls)["revision"]
    view = candidates.apply(
        controls,
        {"op": "register_candidate", "name": "Clone Z", "source": "Plate", "prior_revision": rev},
    )
    other = view["candidates"][-1]["id"]
    candidates.apply(
        controls,
        {
            "op": "merge",
            "candidate_id": old,
            "target_id": other,
            "reason": "Merged",
            "prior_revision": view["revision"],
        },
    )
    source = await register(
        controls, pid, sid, "source.pdf", text_pdf(["Archived clone measured at 6 nM."])
    )
    controls.ws.config["agent"]["pdf_measurement_proposals"] = True
    registry, policy = ToolRegistry(), PermissionPolicy.allow_all()
    research._project_context(
        controls.ws, controls.store, sid, registry, policy, controls.ws.agent_options()
    )
    ctx = workspace.tool_context(controls.ws, controls.store, sid, policy)
    result = await invoke(
        registry.get(PROPOSE_PDF.name),
        {
            "material_version_id": source,
            "rows": [
                {
                    "candidate_id": old,
                    "property_name": "KD",
                    "value": 6,
                    "method": "SPR",
                    "unit": "nM",
                    "page": 1,
                    "quote": "Archived clone measured at 6 nM.",
                }
            ],
        },
        ctx,
    )
    assert not result.is_error and json.loads(result.text())["accepted"] == 1
    candidates.apply(
        controls,
        {
            "op": "split",
            "candidate_id": old,
            "reason": "Distinct clones",
            "prior_revision": candidates.snapshot(controls)["revision"],
        },
    )
    (point,) = candidates.detail(controls, old)["measurements"]
    assert point["candidate_id"] == old and point["attribution_status"] == "pending"
    assert not candidates.detail(controls, other)["measurements"]


@pytest.mark.skipif(
    not (sys.platform == "darwin" or which("pdftotext")), reason="needs local PDF reader"
)
async def test_pdf_import_rejects_three_clipped_quantities_and_records_valid_one(tmp_path):
    controls, cid, pid, sid = await setup(tmp_path)
    pages = ["Reading 1 234 nM", "Reading 2 nM / mg", "Reading 3 nM or less", "Reading 4 nM"]
    vid = await register(controls, pid, sid, "report.pdf", text_pdf(pages))
    args = dict(
        material_version_id=vid,
        prior_revision=candidates.snapshot(controls)["revision"],
        rows=[
            dict(
                candidate_id=cid,
                property_name="KD",
                method="SPR",
                unit="nM",
                page=i,
                quote=quote,
                value=value,
            )
            for i, (quote, value) in enumerate(
                [(pages[0], 234), ("Reading 2 nM", 2), ("Reading 3 nM", 3), (pages[3], 4)],
                start=1,
            )
        ],
    )
    receipt = json.loads(await invoke_project(controls, VERIFY_PDF, args))
    assert receipt["accepted"] == 1
    assert [r["row"] for r in receipt["rejected"]] == ["1", "2", "3"]
    (row,) = candidates.snapshot(controls)["measurements"]
    assert row["page"] == 4 and row["value"] == 4


async def test_excel_formatted_identifiers_are_not_silently_matched_to_numeric_alias(tmp_path):
    from zipfile import ZipFile

    from tests.unit.tools.test_measured_readers import xlsx

    controls, cid, pid, sid = await setup(tmp_path)
    view = candidates.apply(
        controls,
        dict(
            op="add_alias",
            candidate_id=cid,
            name="007",
            source="Screen",
            prior_revision=candidates.snapshot(controls)["revision"],
        ),
    )
    view = candidates.apply(
        controls,
        dict(op="register_candidate", name="7", source="Screen", prior_revision=view["revision"]),
    )
    other = view["candidates"][-1]["id"]
    path = tmp_path / "assay.xlsx"
    xlsx(
        path,
        "Assays",
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>KD</t></is></c></row>'
        '<row r="2"><c r="A2" s="1"><v>7</v></c><c r="B2"><v>2</v></c></row>'
        '<row r="3"><c r="A3" t="inlineStr"><is><t>007</t></is></c><c r="B3" s="1"><v>3</v></c></row>'
        '<row r="4"><c r="A4" t="inlineStr"><is><t>7</t></is></c><c r="B4"><v>4</v></c></row>'
        '<row r="5"><c r="A5" s="2"><v>7</v></c><c r="B5"><v>5</v></c></row>'
        '<row r="6" s="1" customFormat="1"><c r="A6"><v>7</v></c><c r="B6"><v>6</v></c></row>'
        '<row r="7"><c r="A7"><v>7</v></c><c r="B7"><v>7</v></c></row>',
    )
    with ZipFile(path, "a") as z:
        z.writestr(
            "xl/styles.xml",
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts><numFmt numFmtId="164" formatCode="000"/></numFmts>'
            '<cellXfs><xf numFmtId="0"/><xf numFmtId="164"/><xf numFmtId="2"/></cellXfs></styleSheet>',
        )
    vid = await register(controls, pid, sid, "results.xlsx", path.read_bytes())
    mid = new_id()
    controls.store.append(
        ev.MeasuredMappingConfirmed(
            project_id=controls.ws.project_id,
            prior_revision=view["revision"],
            mapping_id=mid,
            template="Assay",
            version=1,
            sheet="Assays",
            columns={"candidate": "Sample", "value": "KD"},
            defaults={"property": "KD", "method": "SPR", "unit": "nM"},
        ),
        session_id=None,
        actor=Actor.USER,
    )
    args = dict(
        material_version_id=vid,
        mapping_version_id=mid,
        prior_revision=candidates.snapshot(controls)["revision"],
    )
    receipt = json.loads(await invoke_project(controls, IMPORT_TABLE, args))
    assert receipt["accepted"] == 3
    assert [item["row"] for item in receipt["rejected"]] == ["Assays!B2", "Assays!B5", "Assays!B6"]
    assert all("text" in item["reason"] for item in receipt["rejected"])
    assert [
        (m["candidate_id"], m["value"]) for m in candidates.snapshot(controls)["measurements"]
    ] == [(cid, 3), (other, 4), (other, 7)]
