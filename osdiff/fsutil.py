"""Shared artifact writing, redaction, screenshot masking, and POSIX permissions."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from xml.etree import ElementTree


def private_dir(path):
    """Create a directory and best-effort chmod 0700 on POSIX; Windows inherits existing ACLs."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def private_file(path):
    """Best-effort chmod an existing POSIX artifact to 0600; permission errors are swallowed."""
    path = Path(path)
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def write_text(path, text, *, encoding="utf-8"):
    """Create the artifact's parent, write UTF-8 text, and apply best-effort private permissions."""
    path = Path(path)
    private_dir(path.parent)
    path.write_text(text, encoding=encoding)
    private_file(path)
    return path


def write_json(path, value):
    """Serialize indented JSON through write_text; callers must sanitize sensitive values first."""
    return write_text(path, json.dumps(value, indent=2), encoding="utf-8")


def redact_values(text, values):
    """Redact configured values and their common text representations."""
    result = str(text or "")
    secrets = set()
    for raw in values or []:
        if raw:
            value = str(raw)
            secrets.update((value, repr(value)[1:-1], json.dumps(value)[1:-1],
                            json.dumps(value, ensure_ascii=False)[1:-1]))
    if not secrets:
        return result
    pattern = "|".join(map(re.escape, sorted(secrets, key=lambda value: (-len(value), value))))
    return re.sub(pattern, "<REDACTED>", result)


def redact_data(value, secrets):
    """Redact string values in a JSON-compatible document."""
    if isinstance(value, dict):
        return {key: redact_data(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_data(item, secrets) for item in value]
    return redact_values(value, secrets) if isinstance(value, str) else value


def redact_xml(source, secrets):
    """Redact decoded attributes and text while preserving valid XML."""
    root = ElementTree.fromstring(source)
    for node in root.iter():
        for key, value in node.attrib.items():
            node.set(key, redact_values(value, secrets))
        if node.text:
            node.text = redact_values(node.text, secrets)
        if node.tail:
            node.tail = redact_values(node.tail, secrets)
    return ElementTree.tostring(root, encoding="unicode")


def mask_image_regions(path, regions):
    """Overwrite configured screenshot rectangles in place and reapply private permissions.
    
    Normalized coordinates use image dimensions. No regions means no screenshot
    redaction; region validation and Windows ACL protection are not provided here."""
    if not regions:
        return
    from PIL import Image, ImageDraw
    path = Path(path)
    with Image.open(path).convert("RGB") as img:
        draw = ImageDraw.Draw(img)
        width, height = img.size
        for region in regions:
            if region.get("normalized"):
                x1 = int(float(region.get("x", 0)) * width)
                y1 = int(float(region.get("y", 0)) * height)
                x2 = int((float(region.get("x", 0)) + float(region.get("width", 0))) * width)
                y2 = int((float(region.get("y", 0)) + float(region.get("height", 0))) * height)
            else:
                x1 = int(region.get("x", 0)); y1 = int(region.get("y", 0))
                x2 = x1 + int(region.get("width", 0)); y2 = y1 + int(region.get("height", 0))
            draw.rectangle((x1, y1, x2, y2), fill=(0, 0, 0))
        img.save(path)
    private_file(path)
