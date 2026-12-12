from pathlib import Path
from zipfile import ZipFile

import pytest
from tests.unit.storage.test_institutional_materials import revision

from bioquorum.application import materials, program_record, programs, source_materials
from bioquorum.application.controls import ResearchControls
from bioquorum.application.workspace import init_project, load
from bioquorum.core.enums import Classification
from bioquorum.core.institution import SourceSnapshot
from bioquorum.storage.rebuild import rebuild


def fixture_project(root):
    init_project(root, classification=Classification.INTERNAL)
    (root / "bioquorum.toml").write_text(
        '[institutional_sources.in_lab]\nkind="lims"\nclassification="internal"\n'
        'mode="fixture"\nprojects=["study"]\n'
    )
    return ResearchControls(load(root))


@pytest.mark.anyio
async def test_revision_identity_and_permitted_history_survive_export(tmp_path):
    c = fixture_project(tmp_path)
    program = await programs.create(c, "Study")
    pid = program["id"]
    selected = 0
    snapshots = [
        SourceSnapshot.model_validate(
            {
                **revision(n, mode=mode, status=status).metadata.model_dump(),
                "source_instance": "fixture:v1:lims",
                "content": b"sample,value\nA,4\n" if mode == "snapshot" else None,
            }
        )
        for n, mode, status in [
            (1, "snapshot", "active"),
            (2, "reference", "active"),
            (3, "reference", "withdrawn"),
        ]
    ]

    async def ingest():
        return await source_materials._retain(c, pid, snapshots[selected])

    first = await ingest()
    assert first["id"] == (await ingest())["id"]
    assert Path(tmp_path, first["input_path"]).read_bytes() == snapshots[0].content
    selected = 1
    reference = await ingest()
    assert not reference["content_available"]
    with pytest.raises(ValueError, match=r"onsite|source"):
        materials.download(c, pid, reference["id"])
    selected = 0
    assert (await ingest())["id"] == first["id"]
    selected = 2
    last = await ingest()
    assert last["status"] == "withdrawn"
    assert len(materials.catalog(c, pid)) == 3
    rebuild(c.store.db)
    with ZipFile(await program_record.export(c, pid)) as z:
        assert [n for n in z.namelist() if n.startswith("objects/")] == ["objects/" + first["hash"]]
        assert b"Ask the study custodian" in z.read("handoff.json")


@pytest.mark.anyio
async def test_rejected_content_never_reaches_project_path_or_cas(tmp_path):
    c = ResearchControls(init_project(tmp_path, classification=Classification.PUBLIC))
    pid = (await programs.create(c, "Study"))["id"]
    raw = b"reserved-measurement"
    src = SourceSnapshot.model_validate({**revision(1).metadata.model_dump(), "content": raw})
    with pytest.raises(ValueError, match="clearance"):
        await source_materials._retain(c, pid, src)
    from bioquorum.core.hashing import sha256_bytes

    assert not c.ws.cas().has(sha256_bytes(raw))
    assert not list(tmp_path.glob("institution-*"))


def test_simultaneous_identical_imports_leave_one_workspace_file(tmp_path, monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from bioquorum.application import workspace
    from bioquorum.storage import materials as stored

    c = fixture_project(tmp_path)
    pid = asyncio.run(programs.create(c, "Study"))["id"]
    snapshot = SourceSnapshot.model_validate(
        {
            **revision(1).metadata.model_dump(),
            "source_instance": "fixture:v1:lims",
            "content": b"A,4\n",
        }
    )
    boundary = Barrier(2)
    original = stored.source_versions

    def both_read_empty(*args):
        rows = original(*args)
        if not rows:
            boundary.wait(timeout=5)
        return rows

    def save(_):
        other = ResearchControls(workspace.load(tmp_path))
        return asyncio.run(source_materials._retain(other, pid, snapshot))["id"]

    monkeypatch.setattr(stored, "source_versions", both_read_empty)
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(save, range(2)))
    assert ids[0] == ids[1]
    assert len(list(tmp_path.glob("institution-*"))) == 1
    assert len(c.store.read(None, types=["institutional_revision_imported"])) == 1
