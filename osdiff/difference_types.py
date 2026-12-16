"""Estimate Figma change types using local OCR and screenshot geometry."""

import csv
import shutil
import subprocess
from io import BytesIO, StringIO
from unicodedata import normalize

from PIL import Image, ImageChops, ImageFilter, ImageOps


def _read_text(executable, source, languages):
    """Return recognized lines and bounds without writing screenshots or text to disk."""
    image = source.copy()
    image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    scale_x, scale_y = source.width / image.width, source.height / image.height
    try:
        result = subprocess.run([executable, "stdin", "stdout", "-l", languages, "--psm", "11", "tsv"],
                                input=buffer.getvalue(), capture_output=True, timeout=6, check=True)
        lines = {}
        for row in csv.DictReader(StringIO(result.stdout.decode("utf-8")), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row["level"] != "5" or float(row["conf"]) < 55 or not row["text"].strip():
                continue
            key = (row["block_num"], row["par_num"], row["line_num"])
            x, y, width, height = (int(row[field]) for field in ("left", "top", "width", "height"))
            box = (round(x * scale_x), round(y * scale_y), round((x + width) * scale_x), round((y + height) * scale_y))
            lines.setdefault(key, []).append((row["text"].strip(), box))
        recognized = []
        for line in lines.values():
            words, boxes = zip(*line)
            text = normalize("NFKC", " ".join(words))
            if sum(char.isalnum() for char in text) >= 3:
                left, top, right, bottom = zip(*boxes)
                recognized.append((text, (min(left), min(top), max(right), max(bottom))))
        return recognized
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, AttributeError):
        return []


def _regional_text(lines, bounds):
    """Find text with substantial overlap with a changed region."""
    left, top, right, bottom = bounds
    area = (right - left) * (bottom - top)
    matched = []
    coverage = 0
    for text, (x1, y1, x2, y2) in lines:
        overlap = max(0, min(right, x2) - max(left, x1)) * max(0, min(bottom, y2) - max(top, y1))
        if overlap and overlap >= (x2 - x1) * (y2 - y1) * .25:
            coverage += overlap
            matched.append((text, (x1, y1, x2, y2)))
    return matched if coverage >= area * .12 else []


def _edge_mask(image):
    edges = ImageOps.grayscale(image).filter(ImageFilter.FIND_EDGES)
    # Ignore artificial edges created by cropping, and leave room to search shifts without wrapping.
    return ImageOps.expand(edges.crop((1, 1, image.width - 1, image.height - 1)), border=13).point(
        lambda value: 255 if value > 27 else 0)


def _appearance(before, after, bounds):
    left, top, right, bottom = bounds
    padding = max(4, round(max(right - left, bottom - top) * .08))
    crop = (max(0, left - padding), max(0, top - padding),
            min(before.width, right + padding), min(before.height, bottom + padding))
    patches = [image.crop(crop) for image in (before, after)]
    for patch in patches:
        patch.thumbnail((96, 96), Image.Resampling.LANCZOS)
    a_region, b_region = (image.crop(bounds) for image in (before, after))
    if not ImageChops.difference(a_region, b_region).getbbox():
        return "Unclassified"
    # A flat region changing from one color to another needs no edge evidence.
    flat = all(all(high - low < 16 for low, high in image.getextrema()) for image in (a_region, b_region))
    if flat:
        return "Color"
    if min(patches[0].size) < 5:
        return "Unclassified"
    a, b = map(_edge_mask, patches)
    counts = (a.histogram()[255], b.histogram()[255])
    if min(counts) < 6 or min(counts) < max(counts) * .63:
        return "Image / content"

    def overlap(dx, dy):
        shifted = ImageChops.offset(b, dx, dy)
        return ImageChops.darker(a, shifted).histogram()[255] / max(counts)

    aligned = overlap(0, 0)
    if aligned >= .88:
        return "Color"
    offsets = range(-12, 13, 2)
    best, x, y = max((overlap(dx, dy), dx, dy) for dx in offsets for dy in offsets)
    if best >= .44:
        best = max(overlap(dx, dy) for dx in range(x - 1, x + 2) for dy in range(y - 1, y + 2))
    if best >= .72 and best - aligned >= .26:
        return "Position"
    return "Image / content"


def classify(before, after, regions, languages="eng"):
    """Describe likely visual changes without using the classifications for scoring."""
    ocr = shutil.which("tesseract") if isinstance(languages, str) and languages else None
    before_text, after_text = (_read_text(ocr, image, languages) if ocr else [] for image in (before, after))
    annotations = []
    for index, bounds in enumerate(regions, 1):
        expected, actual = (_regional_text(lines, bounds) for lines in (before_text, after_text))
        kind = _text_type(expected, actual) or _appearance(before, after, bounds)
        if kind in {"Image / content", "Unclassified"} and bool(expected) != bool(actual):
            kind = "Possible text change"
        annotations.append({"number": index, "bounds": list(bounds), "kind": kind})
    return annotations


def _text_type(before, after):
    if not before or not after:
        return None
    if [text for text, _ in before] != [text for text, _ in after]:
        return "Text / string"
    for (_, original), (_, observed) in zip(before, after):
        tolerance = max(3, (original[3] - original[1]) * .12)
        if any(abs(old - new) >= tolerance for old, new in zip(original, observed)):
            return "Position / size"
    return None
