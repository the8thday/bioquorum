"""Bounded FASTA parsing for registered file previews and sequence checks."""

from pathlib import Path


def fasta_records(path: Path, *, max_records: int | None = None) -> list[dict]:
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("Sequence preview supports up to 4 MiB. Download the original.")
    entries = []
    name = None
    parts: list[str] = []

    def finish():
        if not parts:
            raise ValueError("Empty FASTA record")
        if max_records is not None and len(entries) >= max_records:
            raise ValueError("Too many FASTA records")
        entries.append(dict(record=len(entries) + 1, name=name, sequence="".join(parts)))

    with path.open(encoding="utf-8-sig") as stream:
        for raw in stream:
            line = raw.strip()
            if not line or line.startswith(";"):
                continue
            if line.startswith(">"):
                if name is not None:
                    finish()
                name, parts = line[1:].strip(), []
            elif name is None:
                raise ValueError("Expected a FASTA header")
            else:
                parts.append("".join(line.split()))
    if name is None:
        raise ValueError("No FASTA records found")
    finish()
    return entries
