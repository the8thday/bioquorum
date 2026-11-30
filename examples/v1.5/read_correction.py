"""Read both control measurements and their versioned inputs from the offline correction project."""

import argparse
import asyncio
import json
from pathlib import Path
from zipfile import ZipFile

from bioquorum.sdk import open_project


async def read_correction(root: Path) -> list[dict]:
    rows = []
    async with open_project(root) as project:
        (study,) = project.programs()
        materials = project.materials(study.id)
        for session in project.sessions():
            values = [v for v in project.values(session.id) if v.name == "control_mean"]
            if not values:
                continue
            bundle = await project.export(session.id)
            with ZipFile(bundle.path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
            for result in values:
                run = next(r for r in manifest["runs"] if r["run_id"] == result.run_id)
                inputs = {item["content_hash"] for item in run["inputs"]}
                (material,) = [m for m in materials if m.sha256 in inputs]
                rows.append(
                    {
                        "version": material.version,
                        "material_version_id": material.id,
                        "input_sha256": material.sha256,
                        "session_id": session.id,
                        "answer_id": result.answer_id,
                        "run_id": result.run_id,
                        "value": result.value,
                        "unit": result.unit,
                        "bundle_id": bundle.id,
                        "bundle_path": str(bundle.path),
                    }
                )
    return sorted(rows, key=lambda row: row["version"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    print(json.dumps(asyncio.run(read_correction(parser.parse_args().project)), indent=2))
