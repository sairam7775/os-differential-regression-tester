"""Snapshot explicitly selected, shareable inputs for a PDF attachment."""

import hashlib
import json
import os
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path, PurePosixPath
from xml.sax.saxutils import escape
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from osdiff.fsutil import private_dir, private_file


@dataclass
class InputBundle:
    path: Path
    files: list
    omitted: int


def _secret_tokens(values):
    tokens = set()
    for raw in filter(None, values):
        value = str(raw)
        variants = (value, escape(value), json.dumps(value, ensure_ascii=True)[1:-1])
        tokens.update(variant.encode(encoding) for variant in variants for encoding in ("utf-8", "utf-16-le"))
    return tokens


def _contains_secret(path, data, tokens):
    if not tokens:
        return False
    if any(token in data for token in tokens):
        return True
    if path.suffix.lower() == ".xlsx":
        with ZipFile(BytesIO(data)) as workbook:
            for item in workbook.infolist():
                if item.filename.endswith((".xml", ".rels")):
                    entry = workbook.read(item)
                    if any(token in entry for token in tokens):
                        return True
    return False


def snapshot_inputs(paths, output, *, sensitive_values=()):
    """Archive original bytes with portable paths, omitting files with known secrets."""
    paths = list(dict.fromkeys(Path(path).expanduser().resolve() for path in paths))
    if not paths:
        return None
    try:
        common = Path(os.path.commonpath([path.parent for path in paths]))
    except ValueError:
        common = None  # Windows inputs can be on different volumes.
    tokens = _secret_tokens(sensitive_values)
    files = []
    omitted = 0
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for index, path in enumerate(paths, 1):
            relative = path.relative_to(common).as_posix() if common else f"input-{index:03d}/{path.name}"
            name = f"files/{relative}"
            if path.suffix.lower() not in {".json", ".xlsx", ".png"} or any(token in name.encode() for token in tokens):
                omitted += 1
                continue
            try:
                data = path.read_bytes()
                if _contains_secret(path, data, tokens):
                    omitted += 1
                    continue
            except (OSError, BadZipFile, RuntimeError):
                omitted += 1
                continue
            archive.writestr(name, data)
            files.append({"path": name, "sha256": hashlib.sha256(data).hexdigest()})
        if files:
            archive.writestr("input-index.json", json.dumps({"files": files, "omitted": omitted}, ensure_ascii=False, indent=2))
    return InputBundle(Path(output), files, omitted)


def export_input_links(bundle, report_root):
    """Publish verified snapshots for direct downloads from the local HTML report."""
    if not bundle or not bundle.files:
        return []
    output = private_dir(report_root / "input-files")
    links = []
    with ZipFile(bundle.path) as archive:
        for index, item in enumerate(bundle.files, 1):
            original = PurePosixPath(item["path"]).relative_to("files")
            name = f"input-{index:03d}{original.suffix.lower()}"
            destination = output / name
            destination.write_bytes(archive.read(item["path"]))
            private_file(destination)
            links.append((original.as_posix(), original.name, f"input-files/{name}"))
    return links
