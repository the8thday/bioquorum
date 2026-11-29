"""Legacy run metadata and textual outputs must not escape through a research bundle."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from bioquorum.application import verify, workspace
from bioquorum.application.controls import ResearchControls
from bioquorum.core import events as ev
from bioquorum.core.enums import Actor
from bioquorum.core.hashing import code_hash
from bioquorum.core.refs import NamedValue
from bioquorum.policy.secrets import register_secret


@pytest.mark.anyio
@pytest.mark.parametrize("location", ["code", "stdout", "value"])
async def test_export_protects_preexisting_sensitive_runs(tmp_path: Path, location: str):
    ws = workspace.init_project(tmp_path)
    controls = ResearchControls(ws)
    sid = controls.new_session("Archive")
    marker = "inert-legacy-credential-" + location
    register_secret(marker)
    code = f"print('{marker}')" if location == "code" else "print(sample)"
    ref = ws.cas().put_bytes(marker.encode()) if location == "stdout" else None
    values = [NamedValue(name="sample", value=marker)] if location == "value" else []
    controls.store.append_chain(
        [
            ev.RunStarted(run_id="old", kernel_id="local", code=code, code_hash=code_hash(code)),
            ev.RunFinished(run_id="old", run_key="legacy", stdout_ref=ref, values=values),
        ],
        session_id=sid,
        actor=Actor.TOOL,
    )
    try:
        result = await verify.export_bundle(controls, sid)
    except ValueError as exc:
        assert marker not in str(exc)
        assert not list((ws.state_dir / "exports").glob("*.zip"))
    else:
        with ZipFile(verify.bundle_file(controls, sid, result["id"])) as bundle:
            for name in bundle.namelist():
                assert marker.encode() not in bundle.read(name)
            assert b"old" in bundle.read("review/limitations.json")


@pytest.mark.parametrize("nested", [False, True])
def test_download_scans_a_preexisting_archive_and_preserves_its_bytes(tmp_path, nested):
    import io
    import json

    from bioquorum.core.hashing import sha256_bytes, sha256_file
    from bioquorum.policy.secrets import SensitiveRecordError

    ws = workspace.init_project(tmp_path)
    controls = ResearchControls(ws)
    sid = controls.new_session("Saved archive")
    bundle_id = "historical"
    path = ws.state_dir / "exports" / (bundle_id + ".zip")
    path.parent.mkdir(exist_ok=True)
    marker = "inert-cached-credential-" + str(nested)
    stdout = ("table\x00" + marker).encode()
    digest = sha256_bytes(stdout)
    child_bytes = io.BytesIO()
    manifest = json.dumps(
        {"spec_version": "1", "run_records": [{"stdout_sha256": digest}]}
    ).encode()
    with ZipFile(child_bytes, "w") as child:
        child.writestr("manifest.json", manifest)
        child.writestr("objects/" + digest, stdout)
    if nested:
        manifest = b'{"schema":"bioquorum-program/1"}'
        with ZipFile(path, "w") as program:
            program.writestr("manifest.json", manifest)
            program.writestr("sessions/member.zip", child_bytes.getvalue())
    else:
        path.write_bytes(child_bytes.getvalue())
    controls.store.append(
        ev.BundleExported(
            bundle_id=bundle_id, path=path.name, manifest_hash=sha256_bytes(manifest)
        ),
        session_id=sid,
        actor=Actor.USER,
    )
    original = sha256_file(path)
    assert verify.bundle_file(controls, sid, bundle_id) == path
    register_secret(marker)
    with pytest.raises(SensitiveRecordError) as exc:
        verify.bundle_file(controls, sid, bundle_id)
    assert marker not in str(exc.value)
    assert sha256_file(path) == original
