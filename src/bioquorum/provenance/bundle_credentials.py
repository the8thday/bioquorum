"""Apply current credential rules to a portable archive before distributing its bytes."""

import json
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

from bioquorum.policy.secrets import check_recordable_stream, require_recordable


def check_recordable_json(data: Any) -> None:
    """Inspect decoded strings too: a writer may have escaped part of a credential."""
    if isinstance(data, str):
        require_recordable(data)
    elif isinstance(data, list):
        for value in data:
            check_recordable_json(value)
    elif isinstance(data, dict):
        for name, value in data.items():
            require_recordable(name)
            if not isinstance(value, (list, dict)):
                require_recordable(json.dumps({name: value}, ensure_ascii=False))
            check_recordable_json(value)


def _check_members(archive: ZipFile, *, nested: bool = False) -> None:
    with archive.open("manifest.json") as file:
        manifest = json.load(file)
    if not isinstance(manifest, dict):
        raise ValueError("Invalid research archive manifest")
    check_recordable_json(manifest)
    stdout = {
        "objects/" + row["stdout_sha256"]
        for row in manifest.get("run_records", ())
        if row.get("stdout_sha256")
    }
    require_recordable(archive.comment.decode("utf-8", errors="replace"))
    for info in archive.infolist():
        name = info.filename
        require_recordable(name)
        require_recordable(info.comment.decode("utf-8", errors="replace"))
        if info.is_dir() or name == "manifest.json":
            continue
        with archive.open(info) as stream:
            if name.startswith("sessions/") and name.endswith(".zip"):
                if nested:
                    raise ValueError("Unexpected nested program archive")
                with ZipFile(stream) as child:
                    _check_members(child, nested=True)
            elif name == "conversation.jsonl":
                for line in stream:
                    require_recordable(line.decode("utf-8"))
                    check_recordable_json(json.loads(line))
            elif name.endswith(".json"):
                # Text annotations and evidence may themselves contain quoted JSON strings.
                check_recordable_json(json.load(stream))
            else:
                known_text = (
                    name in stdout
                    or name.startswith(("runs/", "env/"))
                    or name.endswith((".py", ".R", ".md", ".sh"))
                )
                check_recordable_stream(stream, known_text=known_text)


def check_bundle_credentials(path: Path) -> None:
    """Scan the recorded archive itself, including a program's portable session archives."""
    try:
        with ZipFile(path) as archive:
            _check_members(archive)
    except (BadZipFile, KeyError, UnicodeError, json.JSONDecodeError):
        raise ValueError("The research archive could not be read") from None
