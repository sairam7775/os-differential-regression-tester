"""Compare verified app checkpoints with an approved local Figma export."""

from __future__ import annotations

import hashlib
import json
from io import BytesIO

from PIL import Image, ImageCms

from osdiff import compare
from osdiff.fsutil import private_file
from osdiff.system_ui import is_system_step

_MAX_PIXELS = 16_000_000


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError(f"Enter a design {field} of 1–200 characters.")
    return value.strip()


def _integers(value, length, field):
    if not isinstance(value, list) or len(value) != length or any(type(n) is not int for n in value):
        raise ValueError(f"{field} needs {length} whole pixel values.")
    return value


def _crop(value, size, field):
    left, top, right, bottom = _integers(value, 4, field)
    if not (0 <= left < right <= size[0] and 0 <= top < bottom <= size[1]):
        raise ValueError(f"{field} must lie within its image.")
    return left, top, right, bottom


def load_manifest(path, scenarios, platform):
    """Bind an explicit, unique set of app checkpoints before touching the device."""
    if path.stat().st_size > 256 * 1024:
        raise ValueError("The design manifest is too large.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Use a version 1 design manifest.")
    if set(data) != {"version", "revision", "frames"}:
        raise ValueError("The design manifest needs version, revision, and frames.")
    revision = _text(data["revision"], "revision")
    entries = data["frames"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 50:
        raise ValueError("Map between 1 and 50 design frames.")
    available = {(scenario["name"], step["id"]) for scenario in scenarios for step in scenario["steps"]
                 if step["type"] == "checkpoint" and not is_system_step(step)
                 and platform in step.get("platforms", [platform])}
    frames = {}
    for entry in entries:
        required = {"scenario", "checkpoint", "frame", "png"}
        optional = {"screenshotSize", "crop", "ignoreRegions", "maxChangedRatio"}
        if not isinstance(entry, dict) or not required <= entry.keys() or entry.keys() - required - optional:
            raise ValueError("A design frame needs scenario, checkpoint, frame, and png fields.")
        key = (_text(entry["scenario"], "scenario"), _text(entry["checkpoint"], "checkpoint"))
        if key not in available or key in frames:
            raise ValueError(f"Unknown or duplicate app checkpoint {key[0]} / {key[1]}.")
        png = (path.parent / _text(entry["png"], "PNG path")).resolve()
        if not png.is_relative_to(path.parent.resolve()) or png.suffix.lower() != ".png" or not png.is_file():
            raise ValueError("Place each reference PNG alongside the manifest or in a subfolder.")
        budget = entry.get("maxChangedRatio", .005)
        if type(budget) not in (int, float) or not 0 <= budget <= .1:
            raise ValueError("maxChangedRatio must be between 0 and 0.1.")
        try:
            with Image.open(png) as reference:
                if reference.format != "PNG" or reference.width * reference.height > _MAX_PIXELS or reference.is_animated:
                    raise ValueError("Use a static PNG of at most 16 megapixels.")
                size = reference.size
        except Image.DecompressionBombError as exc:
            raise ValueError("Use a static PNG of at most 16 megapixels.") from exc
        source_size = tuple(_integers(entry.get("screenshotSize", list(size)), 2, "screenshotSize"))
        if min(source_size) < 1 or source_size[0] * source_size[1] > _MAX_PIXELS:
            raise ValueError("screenshotSize must describe a positive image of at most 16 megapixels.")
        crop = _crop(entry.get("crop", [0, 0, *source_size]), source_size, "crop")
        if (crop[2] - crop[0], crop[3] - crop[1]) != size:
            raise ValueError(f"Export the frame for {key[1]} at its exact viewport size in pixels.")
        masks = entry.get("ignoreRegions", [])
        if not isinstance(masks, list) or len(masks) > 20:
            raise ValueError("ignoreRegions takes up to 20 rectangles.")
        regions = []
        for mask in masks:
            x1, y1, x2, y2 = _crop(mask, size, "ignoreRegions rectangle")
            regions.append({"x": x1, "y": y1, "width": x2 - x1 - 1, "height": y2 - y1 - 1})
        frames[key] = {"name": _text(entry["frame"], "frame name"), "png": png, "size": size,
                       "screenshotSize": source_size, "crop": crop, "ignoreRegions": regions, "budget": budget}
    return revision, frames


def _save_srgb(source, destination, *, crop=None):
    with Image.open(source) as image:
        if image.format != "PNG" or image.is_animated or image.width * image.height > _MAX_PIXELS:
            raise ValueError("Expected a static PNG of at most 16 megapixels.")
        profile = image.info.get("icc_profile")
        if crop is not None:
            image = image.crop(crop)
        rgba = image.convert("RGBA")
        if rgba.getchannel("A").getextrema() != (255, 255):
            raise ValueError("Export an opaque Figma frame with its intended background.")
        rgb = rgba.convert("RGB")
        if profile:
            rgb = ImageCms.profileToProfile(rgb, BytesIO(profile), ImageCms.createProfile("sRGB"), outputMode="RGB")
        rgb.info.clear()
        rgb.save(destination)
    private_file(destination)


def stage_references(frames, report_root):
    """Keep the exact reference used by each measurement in the private run."""
    staged = {}
    for index, (key, frame) in enumerate(frames.items(), 1):
        path = report_root / compare.CAPTURES_DIR / f"{index:03d}-figma.png"
        _save_srgb(frame["png"], path)
        with Image.open(path) as reference:
            if reference.size != frame["size"]:
                raise ValueError(f"The export for {key[1]} changed after validation.")
        staged[key] = {**frame, "reference": path, "digest": hashlib.sha256(path.read_bytes()).hexdigest()}
    return staged


def evaluate(output, report_root, platform, frames, comparison_cfg):
    """Score only captured checkpoints with successful scenario execution."""
    summaries = json.loads((output / "run-summary.json").read_text(encoding="utf-8"))
    runs = {run["scenario"]: run for run in summaries}
    results = []
    for index, ((scenario, checkpoint), frame) in enumerate(frames.items(), 1):
        reference = frame["reference"]
        row = {"platform": platform, "scenario": scenario, "checkpoint": checkpoint,
               "comparisonStatus": "INVALID", "riskScore": 100, "severity": "Invalid",
               "behaviorRegressions": [], "images": {"baseline": reference.relative_to(report_root).as_posix()},
               "designFrame": {"name": frame["name"], "sha256": frame["digest"],
                               "maxChangedRatio": frame["budget"], "screenshotSize": frame["screenshotSize"],
                               "crop": frame["crop"], "ignoreRegions": frame["ignoreRegions"]}}
        results.append(row)
        context = f"Figma frame {frame['name']} · limit {frame['budget']:.2%}"
        run = runs.get(scenario, {})
        if run.get("status") != "passed" or checkpoint not in run.get("checkpointsCaptured", []):
            row["reasons"] = [context, "Scenario failed or checkpoint capture was unavailable."]
            continue
        capture = output / scenario / checkpoint / "screen.png"
        candidate = report_root / compare.CAPTURES_DIR / f"{index:03d}-app.png"
        combined = report_root / compare.COMPARISONS_DIR / f"{index:03d}-comparison.png"
        diff = report_root / compare.COMPARISONS_DIR / f"{index:03d}-diff.png"
        try:
            with Image.open(capture) as image:
                if image.size != frame["screenshotSize"]:
                    row["reasons"] = [context, f"Expected screenshot size {frame['screenshotSize']}. Captured {image.size}."]
                    continue
            _save_srgb(capture, candidate, crop=frame["crop"])
            row["images"]["candidate"] = candidate.relative_to(report_root).as_posix()
            cfg = {**comparison_cfg, "ignoreRegions": {platform: frame["ignoreRegions"]}}
            metrics = compare.visual(reference, candidate, diff, cfg, platform,
                                     comparison_out=combined, design_reference=True)
            private_file(diff)
        except ValueError as exc:
            row["reasons"] = [context, str(exc)]
            continue
        except (OSError, ImageCms.PyCMSError, Image.DecompressionBombError):
            row["reasons"] = [context, "The checkpoint PNG could not be read or converted to sRGB."]
            continue
        row["images"].update(diff=diff.relative_to(report_root).as_posix(),
                             comparison=combined.relative_to(report_root).as_posix())
        failed = metrics["changedPixelRatio"] > frame["budget"]
        row.update(visual=metrics, comparisonStatus="FAIL" if failed else "PASS", riskScore=70 if failed else 0,
                   severity="High" if failed else "Low",
                   reasons=[context, "Visual difference exceeds the limit." if failed else "Within visual tolerance."])
    return results
