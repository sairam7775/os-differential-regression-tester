"""Compare persisted checkpoints and render a local HTML/JSON report.

Inputs are per-device run summaries plus screenshot, hierarchy, and state files.
INVALID means comparison evidence is insufficient. FAIL means a candidate
regression. See docs/UI-Review-Guide.pdf for report interpretation.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

from osdiff import DISPLAY_NAME, layout_review, viewport
from osdiff.difference_types import (COMPONENT_HEADERS, COMPONENT_NOTE, component_analysis, component_rows,
                                     PIXEL_HEADERS, classify, geometry_text, measure_region, pixel_note,
                                     pixel_rows, pixel_summary)
from osdiff.fsutil import private_dir, private_file, write_json, write_text
from math import ceil
from statistics import median

from osdiff.evidence import INFRASTRUCTURE
from osdiff.pdf_report import design_capture_notes, write_pdf_report
from osdiff.report_inputs import export_input_links

DEFAULT_HIERARCHY_ATTRIBUTES = (
    "type", "class", "name", "label", "text", "value", "resource-id", "content-desc", "enabled", "clickable",
)
DEFAULT_SEMANTIC_ATTRIBUTES = ("text", "label", "content-desc", "value", "enabled", "checked", "selected")
DEFAULT_CONTROL_STATES = {"enabled": {"true", "1"}, "checked": {"false", "0"}, "selected": {"false", "0"}}
SYSTEM_KINDS = {"permission", "camera", "photo_picker", "file_picker"}
CAPTURES_DIR = "screen-captures"
COMPARISONS_DIR = "screen-comparisons"


def prepare_report_dir(report_root):
    """Create the private report and its two image export directories."""
    root = private_dir(report_root)
    private_dir(root / CAPTURES_DIR)
    private_dir(root / COMPARISONS_DIR)
    return root


def _load(path):
    """Return None for unreadable JSON evidence."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _normalized_attr(key, value, cfg):
    """Replace configured dynamic-value patterns before hierarchy signature comparison."""
    value = str(value)
    namespace_pattern = cfg.get("resourceIdNamespacePattern")
    if key == "resource-id" and namespace_pattern:
        value = re.sub(namespace_pattern, "", value)
    for pattern in cfg.get("hierarchyIgnoreValuePatterns", []):
        value = re.sub(pattern, "<dynamic>", value)
    return value


def _signature_counts(path, cfg):
    """Count attribute/depth/parent signatures, preserving duplicates and returning parse errors."""
    try:
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
        root = ET.fromstring(raw)
    except Exception as exc:
        return Counter(), Counter(), type(exc).__name__

    keys = cfg.get("hierarchyAttributes", DEFAULT_HIERARCHY_ATTRIBUTES)
    if len(root) == 0 and not any(root.get(key) for key in DEFAULT_HIERARCHY_ATTRIBUTES):
        return Counter(), Counter(), "Hierarchy has no captured controls"
    counts = Counter()
    semantics = Counter()
    semantic_keys = cfg.get("semanticAttributes", DEFAULT_SEMANTIC_ATTRIBUTES)

    def walk(element, depth=0, parent_kind="ROOT"):
        attrs = [
            f"{key}={_normalized_attr(key, element.attrib[key], cfg)}"
            for key in keys
            if element.attrib.get(key) not in (None, "")
        ]
        kind = element.attrib.get("type") or element.attrib.get("class") or element.tag
        if attrs:
            signature = f"depth={depth}|parent={parent_kind}|tag={element.tag}|" + "|".join(attrs)
            counts[signature] += 1
        values = tuple((key, _normalized_attr(key, element.attrib[key], cfg))
                       for key in semantic_keys if element.attrib.get(key) not in (None, "")
                       and element.attrib[key].lower() not in DEFAULT_CONTROL_STATES.get(key, ()))
        if values:
            identity = tuple(_normalized_attr(key, element.get(key, ""), cfg)
                             for key in ("resource-id", "name", "type", "class"))
            semantics[identity, values] += 1
        for child in list(element):
            walk(child, depth + 1, kind)

    walk(root)
    if not counts and not semantics:
        return Counter(), Counter(), "Hierarchy contains no usable control evidence"
    return counts, semantics, None


def hierarchy_result(a, b, cfg):
    """Compare hierarchy signatures and changes to UI text and control states."""
    aa, semantic_a, error_a = _signature_counts(a, cfg)
    bb, semantic_b, error_b = _signature_counts(b, cfg)
    if error_a or error_b:
        return {
            "valid": False,
            "ratio": 0.0,
            "baselineError": error_a,
            "candidateError": error_b,
        }
    keys = set(aa) | set(bb)
    intersection = sum(min(aa[key], bb[key]) for key in keys)
    union = sum(max(aa[key], bb[key]) for key in keys)
    return {
        "valid": True,
        "ratio": 1.0 - intersection / union if union else 0.0,
        "semanticChanged": semantic_a != semantic_b,
        "baselineError": None,
        "candidateError": None,
    }


def hierarchy_ratio(a, b, cfg):
    """Return only the difference ratio; callers needing validity must use hierarchy_result."""
    return hierarchy_result(a, b, cfg)["ratio"]


def _mask_regions(img, regions):
    """Black out ignored pixel/normalized regions in a comparison copy, not the stored original."""
    out = img.copy()
    draw = ImageDraw.Draw(out)
    width, height = out.size
    for region in regions:
        if region.get("normalized"):
            x1 = int(region["x"] * width)
            y1 = int(region["y"] * height)
            if region["width"] <= 0 or region["height"] <= 0:
                raise ValueError("Empty ignore region")
            x2 = ceil((region["x"] + region["width"]) * width)
            y2 = ceil((region["y"] + region["height"]) * height)
        else:
            x1 = int(region["x"])
            y1 = int(region["y"])
            x2 = x1 + int(region["width"])
            y2 = y1 + int(region["height"])
        if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
            raise ValueError("Ignored rectangles must have positive area inside the image.")
        draw.rectangle((x1, y1, x2 - 1, y2 - 1), fill="black")
    return out


def _change_regions(mask, limit=6):
    return [bounds for _, bounds, _ in _change_groups(mask, limit)]


def _change_groups(mask, limit=6, raw_delta=None):
    """Group nearby changed pixels and return the largest regions in reading order."""
    if not mask.getbbox():
        return []
    width, height = mask.size
    tile_size = max(6, (max(width, height) + 63) // 64)
    tiles = {}
    for y in range(0, height, tile_size):
        for x in range(0, width, tile_size):
            tile = mask.crop((x, y, min(x + tile_size, width), min(y + tile_size, height)))
            if bounds := tile.getbbox():
                left, top, right, bottom = bounds
                tiles[x // tile_size, y // tile_size] = (x + left, y + top, x + right, y + bottom,
                                                        tile.histogram()[255])

    regions = []
    while tiles:
        origin = next(iter(tiles))
        left, top, right, bottom, count = tiles.pop(origin)
        members = [origin]
        pending = [origin]
        while pending:
            x, y = pending.pop()
            for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if neighbor in tiles:
                    x1, y1, x2, y2, pixels = tiles.pop(neighbor)
                    left, top, right, bottom = min(left, x1), min(top, y1), max(right, x2), max(bottom, y2)
                    count += pixels
                    members.append(neighbor)
                    pending.append(neighbor)
        regions.append((count, (left, top, right, bottom), members))

    largest = sorted(regions, key=lambda region: (-region[0], region[1]))[:limit]
    groups = []
    for count, bounds, members in sorted(largest, key=lambda group: (group[1][1], group[1][0])):
        sample = None
        if raw_delta is not None:
            left, top, right, bottom = bounds
            selection = Image.new("L", (right-left, bottom-top))
            for tx, ty in members:
                x, y = tx*tile_size-left, ty*tile_size-top
                selection.paste(255, (x, y, x+tile_size, y+tile_size))
            selection = ImageChops.darker(selection, mask.crop(bounds))
            delta = ImageChops.darker(selection, raw_delta.crop(bounds))
            peak = delta.getextrema()[1]
            points = delta.point(lambda v: 255 if v == peak else 0) if peak else selection
            row = points.getbbox()[1]
            col = points.crop((0, row, points.width, row+1)).getbbox()[0]
            sample = (left+col, top+row)
        groups.append((count, bounds, sample))
    return groups


def _draw_change_regions(draw, regions, source_size, panel, origin, scale, font):
    """Project measurement coordinates onto a displayed viewport and label each outline."""
    x, y = origin
    width_ratio = panel.width / source_size[0]
    height_ratio = panel.height / source_size[1]
    padding = max(2, round(3 * scale))
    stroke = max(2, round(2 * scale))
    badge_size = min(round(24 * scale), panel.width, panel.height)
    for index, (left, top, right, bottom) in enumerate(regions, 1):
        box = (x + max(0, int(left * width_ratio) - padding), y + max(0, int(top * height_ratio) - padding),
               x + min(panel.width - 1, round(right * width_ratio) - 1 + padding),
               y + min(panel.height - 1, round(bottom * height_ratio) - 1 + padding))
        draw.rectangle(box, outline="white", width=stroke + 2)
        draw.rectangle(box, outline="#b9004c", width=stroke)
        badge_x = min(box[0], x + panel.width - badge_size)
        badge_y = max(y, box[1] - badge_size + stroke)
        draw.rounded_rectangle((badge_x, badge_y, badge_x + badge_size - 1, badge_y + badge_size - 1),
                               radius=stroke, fill="#9b0040", outline="white", width=max(1, stroke // 2))
        draw.text((badge_x + badge_size / 2, badge_y + badge_size / 2), str(index),
                  anchor="mm", fill="white", font=font)


def _write_comparison_image(path, baseline, candidate, aligned_candidate, changed, regions, ratio, threshold,
                            labels, change_regions, annotations, full_ratio):
    """Render the original views and the measured difference mask in a single PNG."""
    difference = ImageOps.grayscale(aligned_candidate).convert("RGB")
    ignored = ImageChops.invert(_mask_regions(Image.new("L", difference.size, 255), regions))
    difference.paste("#536278", mask=ignored)
    highlight = Image.new("RGB", difference.size, "#e60062")
    difference.paste(Image.blend(difference, highlight, 0.86), mask=changed)

    panels = [image.copy() for image in (baseline, candidate, difference)]
    for panel in panels:
        panel.thumbnail((1440, 3200), Image.Resampling.LANCZOS)

    panel_width = max(220, max(panel.width for panel in panels))
    panel_height = max(panel.height for panel in panels)
    scale = max(1, panel_width / 330)

    def scaled(value):
        return round(value * scale)

    padding = scaled(22)
    top = scaled(114)
    width = panel_width * 3 + padding * 4
    title_font = ImageFont.load_default(size=scaled(24))
    label_font = ImageFont.load_default(size=scaled(16))
    entries = []
    for region in annotations:
        line = f"{region['number']}   {region['kind']}   /   {region['changedPixels']:,} px"
        if region.get("estimatedGeometry") or region.get("edgeShift"):
            line += "   /   Est. " + geometry_text(region)
        entries.append(line)
    legend_font = label_font
    while entries and max(legend_font.getlength(entry) for entry in entries) > width-2*padding:
        legend_font = ImageFont.load_default(size=legend_font.size-1)
    rows = len(entries)
    footer = scaled(31 + 24 * rows) if rows else 0
    canvas = Image.new("RGB", (width, top + panel_height + padding + footer), "#eef2f7")
    draw = ImageDraw.Draw(canvas)
    heading = f"{ratio:.2%} of pixels changed" if not regions else f"Scored {ratio:.2%}  /  Full {full_ratio:.2%}"
    draw.text((padding, scaled(14)), heading, fill="#182c43", font=title_font)
    draw.rectangle((padding, scaled(52), padding + scaled(13), scaled(65)), fill="#e60062")
    draw.text(
        (padding + scaled(20), scaled(49)), f"Change above threshold ({threshold})",
        fill="#182c43", font=label_font,
    )
    if regions:
        draw.rectangle((padding + scaled(300), scaled(52), padding + scaled(313), scaled(65)), fill="#536278")
        draw.text((padding + scaled(320), scaled(49)), "Ignored region", fill="#182c43", font=label_font)
    if change_regions:
        draw.text((width - padding, scaled(18)), "Numbered regions on the difference map",
                  anchor="rt", fill="#182c43", font=label_font)

    for index, (panel, label) in enumerate(zip(panels, labels)):
        left = padding + index * (panel_width + padding)
        center = left + panel_width // 2
        draw.text((center, scaled(89)), label, anchor="mt", fill="#182c43", font=label_font)
        x = center - panel.width // 2
        draw.rectangle((x - 1, top - 1, x + panel.width, top + panel.height), outline="#a5b1bf")
        canvas.paste(panel, (x, top))
        if index == 2:
            _draw_change_regions(draw, change_regions, changed.size, panel, (x, top), scale, label_font)
    if entries:
        legend_x = padding
        legend_y = top + panel_height + scaled(12)
        draw.text((legend_x, legend_y), "Changed pixels by region   /   Estimated offsets in comparison pixels", fill="#182c43", font=label_font)
        for index, entry in enumerate(entries):
            y = legend_y + scaled(29 + 24 * index)
            draw.text((legend_x, y), entry, fill="#182c43", font=legend_font)
    canvas.save(path)
    private_file(path)


def visual(base, cand, diff_out, cfg, platform, *, comparison_out=None, design_reference=False, capture_insets=None, crop=None, capture_size=None):
    """Measure blurred pixel changes and write an unblurred highlighted overlay.
    
    Candidate pixels are resized for measurement when dimensions differ; original
    sizes are retained in the result. ignoreRegions affects measurement, whereas
    artifactPrivacy.sensitiveRegions is applied before screenshot storage.
    Design comparisons require equal dimensions and measure unmasked pixels."""
    with Image.open(base) as baseline, Image.open(cand) as candidate:
        original_a = baseline.convert("RGB")
        original_b = candidate.convert("RGB")
    dimension_changed = original_a.size != original_b.size
    if design_reference and dimension_changed:
        raise ValueError("Figma frame and app viewport dimensions differ.")
    resized_b = original_b.resize(original_a.size) if dimension_changed else original_b

    sizes = [capture_size or original_b.size] if design_reference else [original_a.size, original_b.size]
    regions, area = viewport.comparison_masks(cfg, platform, sizes, capture_insets or [],
                                               design=design_reference, crop=crop)
    a = _mask_regions(original_a, regions)
    b = _mask_regions(resized_b, regions)

    # A small configurable blur dampens antialiasing/font rasterization noise between OSes
    # without removing meaningful layout changes.
    blur = float(cfg.get("visualBlurRadius", 0.6))
    threshold = int(cfg.get("pixelThreshold", 18))
    total = original_a.width * original_a.height

    def differences(first, second):
        if blur > 0:
            first, second = (im.filter(ImageFilter.GaussianBlur(radius=blur)) for im in (first, second))
        rgb = ImageChops.difference(first, second)
        r, g, blue = rgb.split()
        return rgb, ImageChops.lighter(ImageChops.lighter(r, g), blue)

    diff, max_channel = differences(a, b)
    full_changed = None
    included = None
    if regions:
        included = _mask_regions(Image.new("L", a.size, 255), regions)
        total = included.histogram()[255]
        if not total:
            raise ValueError("No comparable pixels remain.")
        if design_reference:
            if total < a.width * a.height * .75:
                raise ValueError("Ignored regions cover more than 25% of the viewport.")
        full_changed = sum(differences(original_a, resized_b)[1].histogram()[threshold+1:])
        max_channel = ImageChops.multiply(max_channel, included)
    histogram = max_channel.histogram()
    changed = sum(histogram[threshold + 1:])
    means = ImageStat.Stat(diff, mask=included).mean
    delta = sum(means) / (3 * 255)

    changed_mask = max_channel.point(lambda value: 255 if value > threshold else 0)
    overlay = Image.new("RGB", original_a.size, (255, 0, 0))
    result = resized_b.copy()
    result.paste(overlay, (0, 0), mask=changed_mask.point(lambda value: int(value * 0.45)))
    result.save(diff_out)

    raw = ImageChops.difference(a, b).split()
    raw_delta = ImageChops.lighter(ImageChops.lighter(*raw[:2]), raw[2])
    groups = _change_groups(changed_mask, raw_delta=raw_delta)
    change_regions = [bounds for _, bounds, _ in groups]
    if design_reference:
        viewport.inspect_pair(original_a, original_b, included, area, cfg.get("knownDifferences", []))
    annotations = []
    shifts = {}
    if design_reference and change_regions and comparison_out is not None:
        annotations = classify(a, b, change_regions, cfg.get("ocrLanguages", "auto"), shifts=shifts, info=area)
    measurements = []
    for index, group in enumerate(groups):
        kind = annotations[index]["kind"] if annotations else "Visual"
        item = measure_region(a, b, included, group, index+1, kind)
        if item.get("estimatedGeometry"):
            item["kind"] = "Position / size"
            if annotations:
                annotations[index]["kind"] = item["kind"]
        elif index+1 in shifts:
            item["edgeShift"] = shifts[index+1]
        measurements.append(item)
    components = component_analysis(original_a, original_b, included, threshold, blur) if design_reference else []
    if full_changed is None:
        full_changed = changed
    if comparison_out is not None:
        _write_comparison_image(
            comparison_out, original_a, original_b, resized_b, changed_mask,
            regions, changed / max(1, total), threshold,
            ("Figma frame", "App screenshot", "Detected differences") if design_reference
            else ("Baseline", "Candidate", "Detected differences"),
            change_regions, measurements, full_changed / (a.width * a.height),
        )

    return {
        "comparisonArea": area,
        "fullFrame": {"changedPixels": full_changed, "includedPixels": a.width * a.height,
                      "changedPixelRatio": full_changed / (a.width * a.height)},
        **({"designComponents": components} if design_reference else {}),
        "pixelAnalysis": {"threshold": threshold, "blurRadius": blur, "regions": measurements,
                          "otherChangedPixels": changed-sum(g[0] for g in groups)},
        "includedPixels": total, "ignoredPixels": a.width * a.height - total, "changedPixels": changed,
        "changedPixelRatio": changed / total,
        "meanDifference": delta,
        "dimensionChanged": dimension_changed,
        "baselineSize": list(original_a.size),
        "candidateSize": list(original_b.size),
        **({"differenceRegions": annotations} if annotations else {}),
    }


def _behavior(baseline_state, candidate_state, cfg):
    """Compare assertion outcomes and recorded actions."""
    out = []
    baseline_assertions = baseline_state.get("assertions", [])
    candidate_assertions = candidate_state.get("assertions", [])
    for index, baseline in enumerate(baseline_assertions):
        candidate = (
            candidate_assertions[index]
            if index < len(candidate_assertions)
            else {"passed": False, "message": "candidate assertion missing"}
        )
        if baseline.get("passed") and (not candidate.get("passed") or baseline.get("type") != candidate.get("type")):
            out.append(
                {
                    "type": "assertion_regression",
                    "index": index,
                    "baseline": baseline,
                    "candidate": candidate,
                }
            )

    baseline_actions = baseline_state.get("recentActions", [])
    candidate_actions = candidate_state.get("recentActions", [])
    factor = float(cfg.get("durationRegressionFactor", 1.75))
    extra = float(cfg.get("minimumDurationRegressionSeconds", 1.0))
    for index in range(len(baseline_actions)):
        baseline = baseline_actions[index]
        candidate = candidate_actions[index] if index < len(candidate_actions) else None
        if (candidate is None or candidate["status"] != "passed"
                or candidate.get("type") != baseline.get("type")):
            out.append(
                {
                    "type": "action_failure",
                    "index": index,
                    "baseline": baseline,
                    "candidate": candidate,
                }
            )
        else:
            if baseline.get("type") in {"sleep", "wait_for"}:
                continue
            timings = [action.get("durationSamples", [action.get("durationSeconds", 0)]) for action in (baseline, candidate)]
            if any(not isinstance(row, list) or not row or any(type(v) not in (int, float) or not 0 <= v < float("inf")
                                                               for v in row) for row in timings):
                continue
            baseline_duration, candidate_duration = map(median, timings)
            if (
                baseline_duration > 0
                and candidate_duration >= baseline_duration * factor
                and candidate_duration - baseline_duration >= extra
            ):
                out.append(
                    {
                        "type": "duration_regression" if min(map(len, timings)) >= 3 else "timing_observation",
                        "measurement": "Client-observed action duration, including driver overhead",
                        "index": index,
                        "baselineSeconds": baseline_duration,
                        "candidateSeconds": candidate_duration,
                    }
                )
    return out


def _discover(root):
    """Index checkpoints by (scenario, checkpoint) using the two-level state.json layout."""
    root = Path(root)
    out = {}
    if not root.exists():
        return out
    for state in root.glob("*/*/state.json"):
        out[(state.parent.parent.name, state.parent.name)] = state.parent
    return out


def _summary_map(path):
    """Index complete summary records and reject ambiguous execution evidence."""
    data = _load(path)
    if not isinstance(data, list) or not data:
        return None
    entries = {}
    for entry in data:
        if not isinstance(entry, dict):
            return None
        name = entry.get("scenario")
        if not isinstance(name, str) or not name or name in entries or entry.get("status") not in ("passed", "failed"):
            return None
        if (not _valid_actions(entry.get("actions", []))
                or any(not isinstance(entry.get(key), (str, type(None))) for key in ("error", "captureFailedCheckpoint", "failureKind"))
                or any(not isinstance(entry.get(key, False), bool) for key in ("setupFailed", "blockedSystemUI"))):
            return None
        failures = entry.get("checkpointFailures", {})
        if not isinstance(failures, dict) or any(
            not isinstance(failure, dict) or failure.get("kind") not in ("navigation", "evidence")
            or not isinstance(failure.get("error"), str) or not isinstance(failure.get("trace"), list)
            for failure in failures.values()
        ):
            return None
        for key in ("checkpointsExpected", "checkpointsCaptured"):
            values = entry.get(key, [])
            if (not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values)
                    or len(set(values)) != len(values)):
                return None
        entries[name] = entry
    return entries


def _valid_actions(actions):
    return isinstance(actions, list) and all(
        isinstance(action, dict) and action.get("status") in ("passed", "failed")
        and isinstance(action.get("durationSeconds", 0), (int, float))
        and 0 <= action.get("durationSeconds", 0) < float("inf")
        for action in actions
    )


def _checkpoint_state(folder, platform, scenario, checkpoint):
    state = _load(folder / "state.json")
    if (not isinstance(state, dict) or not _valid_actions(state.get("recentActions"))
            or not isinstance(state.get("assertions"), list)
            or any(not isinstance(item, dict) or not isinstance(item.get("passed"), bool)
                   for item in state["assertions"])
            or any(state.get(key) != value for key, value in (
                ("platform", platform), ("scenario", scenario), ("checkpoint", checkpoint)))):
        return None
    return state


def _checkpoint_hierarchy(baseline_dir, candidate_dir, baseline_state, candidate_state, cfg):
    paths = [folder / "source.xml" for folder in (baseline_dir, candidate_dir)]
    kinds = [state.get("verifiedSystemKind") for state in (baseline_state, candidate_state)]
    if kinds == [None, None]:
        return hierarchy_result(*paths, cfg)
    if not isinstance(kinds[0], str) or kinds[0] not in SYSTEM_KINDS or kinds[0] != kinds[1]:
        return {"valid": False, "ratio": 0.0}
    try:
        roots = [ET.parse(path).getroot() for path in paths]
    except (ET.ParseError, OSError):
        return {"valid": False, "ratio": 0.0}
    verified = all(root.tag == "system-ui" and root.get("kind") == kinds[0] and not len(root)
                   for root in roots)
    return {"valid": verified, "ratio": 0.0}


def _execution_failed(entry):
    return (entry["status"] != "passed" or bool(entry.get("setupFailed") or entry.get("captureFailedCheckpoint")
                                              or entry.get("blockedSystemUI"))
            or any(action["status"] != "passed" for action in entry.get("actions", [])))


def _execution_results(results_root, platform, *, summaries=None):
    """Create execution-level INVALID/FAIL rows from run summaries.
    
    A baseline failure or unavailable evidence invalidates the comparison."""
    base_path = Path(results_root) / platform / "baseline" / "run-summary.json"
    cand_path = Path(results_root) / platform / "candidate" / "run-summary.json"
    baseline, candidate = summaries if summaries is not None else (_summary_map(base_path), _summary_map(cand_path))
    output = []

    for role, path, entries in (("baseline", base_path, baseline), ("candidate", cand_path, candidate)):
        if entries is None:
            condition = "invalid" if path.exists() else "missing"
            output.append({
                "platform": platform,
                "scenario": "__run__",
                "checkpoint": "__execution__",
                "comparisonStatus": "INVALID",
                "riskScore": 100,
                "severity": "Invalid",
                "reasons": [f"{role}_run_summary_{condition}"],
                "behaviorRegressions": [],
                "hierarchyChangeRatio": 0.0,
                "visual": {},
                "missingBaseline": role == "baseline",
                "missingCandidate": role == "candidate",
            })
    if output:
        return output

    for scenario in sorted(set(baseline) | set(candidate)):
        b = baseline.get(scenario)
        c = candidate.get(scenario)
        if b is None:
            output.append(
                {
                    "platform": platform,
                    "scenario": scenario,
                    "checkpoint": "__execution__",
                    "comparisonStatus": "INVALID",
                    "riskScore": 100,
                    "severity": "Invalid",
                    "reasons": ["baseline_scenario_missing"],
                    "behaviorRegressions": [],
                    "hierarchyChangeRatio": 0.0,
                    "visual": {},
                    "missingBaseline": True,
                    "missingCandidate": False,
                }
            )
            continue
        if _execution_failed(b):
            capture_failure = b.get("captureFailedCheckpoint")
            reason = "baseline_evidence_unavailable" if capture_failure else "baseline_execution_failed"
            if b.get("blockedSystemUI"):
                reason = "baseline_system_ui_blocked"
            output.append(
                {
                    "platform": platform,
                    "scenario": scenario,
                    "checkpoint": "__execution__",
                    "comparisonStatus": "INVALID",
                    "riskScore": 100,
                    "severity": "Invalid",
                    "reasons": [reason],
                    **({"captureFailedCheckpoint": capture_failure} if capture_failure else {}),
                    "behaviorRegressions": [
                        {
                            "type": reason,
                            "error": b.get("error"),
                        }
                    ],
                    "hierarchyChangeRatio": 0.0,
                    "visual": {},
                    "missingBaseline": False,
                    "missingCandidate": False,
                }
            )
            continue
        if c is None:
            output.append(
                {
                    "platform": platform,
                    "scenario": scenario,
                    "checkpoint": "__execution__",
                    "comparisonStatus": "FAIL",
                    "riskScore": 98,
                    "severity": "Critical",
                    "reasons": ["candidate_scenario_missing"],
                    "behaviorRegressions": [],
                    "hierarchyChangeRatio": 0.0,
                    "visual": {},
                    "missingBaseline": False,
                    "missingCandidate": True,
                }
            )
            continue
        if _execution_failed(c):
            capture_failure = c.get("captureFailedCheckpoint")
            reason = "candidate_evidence_unavailable" if capture_failure else "candidate_execution_failed"
            if c.get("blockedSystemUI"):
                reason = "candidate_system_ui_blocked"
            if c.get("setupFailed"):
                reason = "candidate_session_setup_failed"
            elif not capture_failure and not c.get("blockedSystemUI") and c.get("failureKind") in INFRASTRUCTURE:
                reason = "candidate_" + c["failureKind"] + "_failed"
            invalid = bool(capture_failure or c.get("blockedSystemUI") or c.get("setupFailed")
                           or c.get("failureKind") in INFRASTRUCTURE)
            output.append(
                {
                    "platform": platform,
                    "scenario": scenario,
                    "checkpoint": "__execution__",
                    "comparisonStatus": "INVALID" if invalid else "FAIL",
                    "riskScore": 100 if invalid else 98,
                    "severity": "Invalid" if invalid else "Critical",
                    "reasons": [reason],
                    **({"captureFailedCheckpoint": capture_failure} if capture_failure else {}),
                    "behaviorRegressions": [
                        {
                            "type": reason,
                            "error": c.get("error"),
                        }
                    ],
                    "hierarchyChangeRatio": 0.0,
                    "visual": {},
                    "missingBaseline": False,
                    "missingCandidate": False,
                }
            )
    return output


def _score(item, cfg):
    """Assign the maximum applicable risk score and reason labels, rather than summing scores."""
    if item["missingCandidate"]:
        reasons = ["checkpoint_missing_on_new_os"]
        if item.get("candidateNavigationFailure"):
            reasons.append("candidate_navigation_failed")
        return 98, reasons
    if item["missingBaseline"]:
        return 60, ["baseline_coverage_missing"]
    score = 0
    reasons = []
    if item.get("candidateNavigationFailure"):
        score = 98
        reasons.append("candidate_navigation_failed")
    for behavior in item["behaviorRegressions"]:
        if behavior["type"] in ("assertion_regression", "action_failure"):
            score = max(score, 92)
            reasons.append(behavior["type"])
        elif behavior["type"] == "timing_observation":
            score = max(score, 40)
            reasons.append("timing_review_insufficient_samples")
        elif behavior["type"] == "duration_regression":
            score = max(score, 55)
            reasons.append("performance_regression")

    visual_result = item["visual"]
    if visual_result.get("dimensionChanged"):
        score = max(score, 80)
        reasons.append("screen_dimensions_changed")

    changed_ratio = float(visual_result.get("changedPixelRatio", 0))
    mean_difference = float(visual_result.get("meanDifference", 0))
    if changed_ratio >= float(cfg.get("changedPixelRatioFailure", 0.05)):
        score = max(score, 70)
        reasons.append("large_visual_change")
    elif changed_ratio >= float(cfg.get("changedPixelRatioWarning", 0.01)):
        score = max(score, 45)
        reasons.append("visual_change")

    if mean_difference >= float(cfg.get("meanDifferenceWarning", 0.015)):
        score = max(score, 45)
        reasons.append("mean_visual_difference")

    if item["hierarchyChangeRatio"] >= float(
        cfg.get("hierarchyChangeWarningRatio", 0.15)
    ):
        score = max(score, 50)
        reasons.append("ui_hierarchy_change")
    if item.get("semanticChanged"):
        score = max(score, 45)
        reasons.append("ui_semantics_changed")
    return score, sorted(set(reasons))


def _severity(score):
    """Map numeric risk to Low/Medium/High/Critical thresholds; validity is handled separately."""
    return (
        "Critical"
        if score >= 90
        else "High"
        if score >= 70
        else "Medium"
        if score >= 40
        else "Low"
    )


def _export_captures(results_root, platform, report_root):
    """Copy readable captures and retain failures without linking unusable files."""
    captures = {}
    failures = {}
    for role in ("baseline", "candidate"):
        role_root = results_root / platform / role
        for screenshot in role_root.glob("*/*/screen.png"):
            scenario, checkpoint, _ = screenshot.relative_to(role_root).parts
            try:
                with Image.open(screenshot) as image:
                    image.load()
                folder = private_dir(report_root / CAPTURES_DIR / platform / scenario / checkpoint)
                destination = folder / f"{role}.png"
                shutil.copyfile(screenshot, destination)
            except (OSError, ValueError, Image.DecompressionBombError):
                failures.setdefault((scenario, checkpoint), []).append(f"{role}_screenshot_unavailable")
                continue
            private_file(destination)
            captures.setdefault((scenario, checkpoint), {})[role] = destination.relative_to(report_root).as_posix()
    return captures, failures


def compare_platform(results_root, platform, cfg, report_root):
    """Join checkpoint artifacts without losing readable captures when evidence is incomplete."""
    results_root = Path(results_root)
    report_root = prepare_report_dir(report_root)
    baseline = _discover(results_root / platform / "baseline")
    candidate = _discover(results_root / platform / "candidate")
    captures, capture_failures = _export_captures(results_root, platform, report_root)
    roles = ("baseline", "candidate")
    summaries = tuple(_summary_map(results_root / platform / role / "run-summary.json") for role in roles)
    candidate_issues = {
        (scenario, checkpoint): failure for scenario, entry in (summaries[1] or {}).items()
        for checkpoint, failure in entry.get("checkpointFailures", {}).items()
    }
    output = _execution_results(results_root, platform, summaries=summaries)
    for role, entries, discovered in zip(roles, summaries, (baseline, candidate)):
        if entries is None:
            continue
        captured_scenarios = {scenario for scenario, _checkpoint in discovered}
        for scenario, entry in entries.items():
            promised = set(entry.get("checkpointsCaptured", []))
            if not _execution_failed(entry):
                promised.update(entry.get("checkpointsExpected", []))
                if scenario not in captured_scenarios and not promised:
                    capture_failures.setdefault((scenario, "__no_checkpoints__"), ["no_checkpoints_captured"])
            for checkpoint in promised:
                key = (scenario, checkpoint)
                route_failure = (role == "candidate" and checkpoint not in entry.get("checkpointsCaptured", [])
                                 and candidate_issues.get(key, {}).get("kind") == "navigation")
                if key not in discovered and not route_failure:
                    capture_failures.setdefault((scenario, checkpoint), []).append(f"{role}_checkpoint_state_missing")
        for scenario, checkpoint in discovered:
            entry = entries.get(scenario)
            if entry is None or ("checkpointsCaptured" in entry and checkpoint not in entry["checkpointsCaptured"]):
                capture_failures.setdefault((scenario, checkpoint), []).append(f"{role}_checkpoint_unrecorded")
    for row in output:
        if checkpoint := row.get("captureFailedCheckpoint"):
            capture_failures.setdefault((row["scenario"], checkpoint), []).extend(row["reasons"])

    checkpoint_keys = sorted(set(baseline) | set(candidate) | set(captures) | set(capture_failures) | set(candidate_issues))
    if not checkpoint_keys:
        # A successful run with zero checkpoints is not a valid compatibility result.
        if not any(item.get("comparisonStatus") == "INVALID" for item in output):
            output.append(
                {
                    "platform": platform,
                    "scenario": "__coverage__",
                    "checkpoint": "__no_checkpoints__",
                    "comparisonStatus": "INVALID",
                    "riskScore": 100,
                    "severity": "Invalid",
                    "reasons": ["no_checkpoints_captured"],
                    "behaviorRegressions": [],
                    "hierarchyChangeRatio": 0.0,
                    "visual": {},
                    "missingBaseline": False,
                    "missingCandidate": False,
                }
            )
        return output

    for scenario, checkpoint in checkpoint_keys:
        baseline_dir = baseline.get((scenario, checkpoint))
        candidate_dir = candidate.get((scenario, checkpoint))
        item = {
            "platform": platform,
            "scenario": scenario,
            "checkpoint": checkpoint,
            "comparisonStatus": "PASS",
            "missingBaseline": baseline_dir is None,
            "missingCandidate": candidate_dir is None,
            "behaviorRegressions": [],
            "hierarchyChangeRatio": 0.0,
            "visual": {},
        }
        images = captures.get((scenario, checkpoint), {})
        failure = candidate_issues.get((scenario, checkpoint))
        if failure and failure["kind"] == "navigation":
            item["candidateNavigationFailure"] = True
        evidence_errors = list(capture_failures.get((scenario, checkpoint), []))
        if any(entries is None for entries in summaries):
            evidence_errors.append("checkpoint_execution_unverified")
        if images:
            item["images"] = images
            for role, folder in zip(roles, (baseline_dir, candidate_dir)):
                if role in images and folder is None:
                    evidence_errors.append(f"{role}_checkpoint_state_missing")
        if not baseline_dir and not candidate_dir:
            evidence_errors.append("checkpoint_state_missing")
        if baseline_dir and candidate_dir:
            baseline_state = _checkpoint_state(baseline_dir, platform, scenario, checkpoint)
            candidate_state = _checkpoint_state(candidate_dir, platform, scenario, checkpoint)
            if baseline_state is None or candidate_state is None:
                evidence_errors.append("checkpoint_state_invalid")
            elif any(not assertion["passed"] for assertion in baseline_state["assertions"]):
                evidence_errors.append("baseline_checkpoint_assertion_failed")
            elif any(action["status"] == "failed" for action in baseline_state["recentActions"]):
                evidence_errors.append("baseline_checkpoint_action_failed")
            else:
                item["behaviorRegressions"] = _behavior(baseline_state, candidate_state, cfg)
                metadata = candidate_state.get("metadata")
                if (isinstance(metadata, dict) and metadata.get("destinationVerified") is False
                        and not item.get("candidateNavigationFailure")):
                    evidence_errors.append("candidate_destination_unverified")
            hierarchy = _checkpoint_hierarchy(
                baseline_dir, candidate_dir, baseline_state or {}, candidate_state or {}, cfg)
            item["hierarchyChangeRatio"] = hierarchy["ratio"]
            item["hierarchyValid"] = hierarchy["valid"]
            if hierarchy.get("semanticChanged"):
                item["semanticChanged"] = True
            if not hierarchy["valid"]:
                item["comparisonStatus"] = "INVALID"
                item["riskScore"] = 100
                item["severity"] = "Invalid"
                item["reasons"] = ["hierarchy_capture_invalid"]
                item["behaviorRegressions"].append({
                    "type": "hierarchy_capture_invalid",
                    "baselineError": hierarchy.get("baselineError"),
                    "candidateError": hierarchy.get("candidateError"),
                })
            missing_screens = [
                f"{role}_screenshot_missing" for role in ("baseline", "candidate")
                if role not in images
            ]
            if missing_screens:
                item.update(comparisonStatus="INVALID", riskScore=100, severity="Invalid")
                item.setdefault("reasons", []).extend(missing_screens)
            else:
                try:
                    folder = private_dir(report_root / COMPARISONS_DIR / platform / scenario / checkpoint)
                    diff_image = folder / "diff.png"
                    comparison_image = folder / "comparison.png"
                    item["visual"] = visual(
                        report_root / images["baseline"], report_root / images["candidate"],
                        diff_image, cfg, platform, comparison_out=comparison_image,
                        capture_insets=[(state or {}).get("systemInsets") for state in (baseline_state, candidate_state)],
                    )
                    private_file(diff_image)
                    images["diff"] = diff_image.relative_to(report_root).as_posix()
                    images["comparison"] = comparison_image.relative_to(report_root).as_posix()
                except (OSError, ValueError, Image.DecompressionBombError):
                    evidence_errors.append("comparison_image_unavailable")

        if evidence_errors:
            item.update(comparisonStatus="INVALID", riskScore=100, severity="Invalid")
            item.setdefault("reasons", []).extend(evidence_errors)
        if failure:
            item["behaviorRegressions"].append({
                "type": "candidate_navigation_failed" if failure["kind"] == "navigation" else "candidate_evidence_unavailable",
                "error": failure["error"],
                "trace": failure["trace"],
            })
        if item.get("comparisonStatus") != "INVALID":
            score, reasons = _score(item, cfg)
            item["riskScore"] = score
            item["severity"] = _severity(score)
            item["reasons"] = reasons
            if score >= 70:
                item["comparisonStatus"] = "FAIL"
            elif score >= 40:
                item["comparisonStatus"] = "REVIEW"
        output.append(item)
    return output


def _e(value):
    """Escape dynamic text and attributes before inserting them into local report HTML."""
    return html.escape(str(value), quote=True)


def _image_href(path):
    """Encode a relative image path for use in a local HTML report."""
    return quote(path.replace("\\", "/"))


def _layout_details(review):
    figures = []
    for page in review["pages"]:
        label = "Numbered layout comparison" if "-layout-" in page else "Component close-ups"
        src = _image_href(page)
        figures.append(f"<figure class='comparison'><a href='{src}'>"
                       f"<img loading='lazy' src='{src}' alt='{label}'></a>"
                       f"<figcaption><a href='{src}'>Open {label.lower()}</a></figcaption></figure>")
    rows = "".join(f"<tr><td>{item['number']}</td><td>{_e(item['label'])}</td>"
                   f"<td>{_e(item['category'])}</td><td>{_e(' · '.join(item['details']))}</td></tr>"
                   for item in review["findings"])
    table = ("<table><thead><tr><th>#</th><th>Area</th><th>Type</th><th>Design to app</th>"
             f"</tr></thead><tbody>{rows}</tbody></table>") if rows else ""
    extra = ("<details><summary>More comparison pages and close-ups</summary>"
             + "".join(figures[1:]) + "</details>") if len(figures) > 1 else ""
    return f"<h3>Layout review</h3><p>{_e(layout_review.summary(review))}</p>{figures[0]}{table}{extra}"



def _component_details(visual, images):
    if "designComponents" not in visual:
        return ""
    blocks = visual["designComponents"]
    if not blocks:
        return "<p>No distinct design blocks detected. See screen differences below.</p>"
    width, height = visual["baselineSize"]

    def preview(key, box):
        if key not in images or not box:
            return ""
        x, y, w, h = box
        style = (f"width:{100*width/w:.5f}%;height:{100*height/h:.5f}%;"
                 f"left:{-100*x/w:.5f}%;top:{-100*y/h:.5f}%")
        return (f"<div class='block-preview' style='aspect-ratio:{w}/{h};width:{min(100, 72*w/h):.2f}px'>"
                f"<img loading='lazy' src='{_image_href(images[key])}' style='{style}' alt='{key} crop'></div>")

    headers = "".join(f"<th>{_e(header)}</th>" for header in COMPONENT_HEADERS)
    rows = []
    for block, values in zip(blocks, component_rows(blocks)):
        previews = {1: preview("baseline", block["before"]), 2: preview("candidate", block.get("after"))}
        cells = "".join(f"<td>{previews.get(i, '')}{_e(value)}</td>" for i, value in enumerate(values))
        rows.append(f"<tr>{cells}</tr>")
    return ("<details open class='pixel-table'><summary>Design component comparison</summary>"
            f"<p>{_e(COMPONENT_NOTE)}</p><table><thead><tr>{headers}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></details>")


def _pixel_details(visual, images, labels):
    analysis = visual["pixelAnalysis"]
    summary = f"<p class='pixel-summary'>{_e(pixel_summary(visual))}</p>"
    if not analysis["regions"]:
        return summary
    headers = "".join(f"<th>{_e(value)}</th>" for value in PIXEL_HEADERS)
    width, height = visual["baselineSize"]
    rows = []
    for region, values in zip(analysis["regions"], pixel_rows(analysis)):
        cells = "".join(f"<td>{_e(value)}</td>" for value in values)
        rows.append(f"<tr>{cells}</tr>")
        left, top, right, bottom = region["bounds"]
        pad = max(12, min(60, max(right-left, bottom-top)//4))
        x, y = max(0, left-pad), max(0, top-pad)
        w, h = min(width, right+pad)-x, min(height, bottom+pad)-y
        # Identical grid and crop for both original images and the highlighted overlay.
        style = (f"width:{100*width/w:.5f}%;height:{100*height/h:.5f}%;"
                 f"left:{-100*x/w:.5f}%;top:{-100*y/h:.5f}%")
        crops = "".join(
            f"<figure><figcaption>{_e(label)}</figcaption>"
            f"<div style='aspect-ratio:{w}/{h};max-width:{round(350*w/h, 3)}px'>"
            f"<img loading='lazy' style='{style}' src='{_image_href(images[key])}' alt='{_e(label)}'></div></figure>"
            for key, label in labels.items() if key in images)
        if crops:
            rows.append(f"<tr><td colspan='5'><details><summary>Inspect region {region['number']}</summary>"
                        f"<div class='pixel-crops'>{crops}</div></details></td></tr>")
    return (summary + "<details open class='pixel-table'><summary>Pixel analysis at fixed screen coordinates</summary>"
            f"<p class='small'>{_e(pixel_note(visual))}</p><table><thead><tr>{headers}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></details>")


def write_report(report_root, results, project_name="Mobile App", coverage=None, provenance=None, *,
                 installed_apps=None, run_details=None, input_bundle=None):
    """Write HTML, PDF, and JSON with authoritative overall status.
    
    INVALID outranks FAIL, then REVIEW, then PASS."""
    report_root = prepare_report_dir(report_root)
    results = sorted(
        results,
        key=lambda result: (
            result.get("comparisonStatus") != "INVALID",
            -result["riskScore"],
            result["platform"],
            result["scenario"],
            result["checkpoint"],
        ),
    )
    rows = []
    details = []
    title = "OS Differential Regression Report"
    design = (run_details or {}).get("designReference")
    baseline_label, candidate_label = "Old stable OS", "New OS"
    scope = (
        "<p>Compared the same app journeys on the old stable OS and the new OS. "
        "Functional differences are weighted more heavily than visual changes.</p>"
    )
    if design:
        title = "Figma Design Comparison"
        baseline_label, candidate_label = "Figma frame", "App screenshot"
        target = next(iter(run_details.get("targets", [])), {})
        scope = (
            f"<p><b>Design revision:</b> {_e(design['revision'])}<br>"
            f"<b>App:</b> {_e(target.get('appId', ''))}<br>"
            f"<b>Device and OS:</b> {_e(target.get('model') or 'Model unavailable')} · "
            f"{_e(target.get('osVersion') or 'Version unavailable')}<br>"
            "Results cover the mapped visual checkpoints.</p>"
        )
        scope += "".join(f"<p>{_e(note)}</p>" for note in design_capture_notes(design))
    elif installed_apps:
        title = "Same-Device App Comparison"
        baseline_label = f"Baseline · {installed_apps['baselineAppId']}"
        candidate_label = f"Candidate · {installed_apps['candidateAppId']}"
        scope = (
            f"<p><b>Baseline app</b> {_e(installed_apps['baselineAppId'])}<br>"
            f"<b>Candidate app</b> {_e(installed_apps['candidateAppId'])}<br>"
            f"<b>Shared OS</b> {_e(installed_apps['platform'])} "
            f"{_e(installed_apps['osVersion'] or 'version unavailable')}<br>"
            "The apps ran the selected scenarios sequentially on the same device. "
            "Relaunch preserved existing app data.</p>"
        )
    elif any(reason.startswith(("run_error:", "run_cancelled"))
             for row in results for reason in row.get("reasons", [])):
        if (run_details or {}).get("mode") == "compare-installed":
            title = "Same-Device App Comparison"
        scope = "<p>The run ended before comparison results were available.</p>"
    for index, result in enumerate(results):
        reason = ", ".join(result["reasons"]) or "No material regression"
        rows.append(
            f"<tr><td>{_e(result.get('comparisonStatus',''))}</td>"
            f"<td>{result['riskScore']}</td><td>{_e(result['severity'])}</td>"
            f"<td>{_e(result['platform'])}</td><td>{_e(result['scenario'])}</td>"
            f"<td><a href='#d{index}'>{_e(result['checkpoint'])}</a></td>"
            f"<td>{_e(reason)}</td></tr>"
        )
        images = result.get("images", {})
        panels = ""
        if images:
            labels = {
                "baseline": baseline_label, "candidate": candidate_label, "diff": "Highlighted difference",
            }
            figures = "".join(
                f"<figure><figcaption>{_e(label)}</figcaption>"
                f"<img src='{_image_href(images[role])}' alt='{_e(label)}'></figure>"
                for role, label in labels.items() if role in images
            )
            panels = f"<div class='images'>{figures}</div>"
            if images.get("comparison"):
                comparison_image = _image_href(images["comparison"])
                panels = (
                    f"<figure class='comparison'><a href='{comparison_image}'>"
                    f"<img src='{comparison_image}' alt='Side-by-side screenshots and marked differences' loading='lazy'></a>"
                    f"<figcaption><a href='{comparison_image}'>Open full-size comparison</a></figcaption></figure>"
                    f"<details><summary>Individual screenshots and pixel overlay</summary>{panels}</details>"
                )
        visual_result = result.get("visual", {})
        if design:
            ratio = visual_result.get("changedPixelRatio")
            metrics = "" if ratio is None else f"<p><b>Changed pixels:</b> {ratio:.2%}</p>"
            if annotations := visual_result.get("differenceRegions"):
                kinds = ", ".join(f"{item['number']}. {item['kind']}" for item in annotations)
                metrics += f"<p><b>Likely change types</b> · {_e(kinds)}</p>"
            execution = ""
        else:
            def ratio_text(value):
                return "Unavailable" if value is None else f"{value:.2%}"
            hierarchy = result.get("hierarchyChangeRatio") if result.get("hierarchyValid") else None
            metrics = (
                f"<p><b>Changed pixels:</b> {ratio_text(visual_result.get('changedPixelRatio'))} &nbsp; "
                f"<b>Mean difference:</b> {ratio_text(visual_result.get('meanDifference'))} &nbsp; "
                f"<b>UI hierarchy change:</b> {ratio_text(hierarchy)}</p>"
            )
            behavior_json = _e(json.dumps(result["behaviorRegressions"], indent=2))
            execution = f"<h3>Behavior / execution differences</h3><pre>{behavior_json}</pre>"
        if review_data := visual_result.get("layoutReview"):
            label = "Pixel comparison and originals" if images.get("comparison") else "Original screenshots"
            panels = _layout_details(review_data) + f"<details><summary>{label}</summary>{panels}</details>"
        if visual_result.get("pixelAnalysis"):
            metrics = "" if design else metrics
            if area_text := viewport.describe(visual_result):
                metrics += f"<p class='pixel-summary'>{_e(area_text)}</p>"
            panels += _component_details(visual_result, images)
            panels += _pixel_details(visual_result, images, labels if images else {})
        details.append(
            f"<section id='d{index}'><h2>{_e(result['platform'])} · "
            f"{_e(result['scenario'])} · {_e(result['checkpoint'])}</h2>"
            f"<p><b>Status:</b> {_e(result.get('comparisonStatus',''))} &nbsp; "
            f"<b>Risk:</b> {result['riskScore']} ({_e(result['severity'])}) &nbsp; "
            f"<b>Reason:</b> {_e(reason)}</p>"
            f"{metrics}{panels}{execution}</section>"
        )

    css = """body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:28px;line-height:1.45}
.banner-invalid{padding:12px;background:#fff3cd;border:1px solid #e0b800;margin:16px 0}
.coverage-grid{display:flex;gap:16px;flex-wrap:wrap;margin:14px 0 26px}.coverage-card{border:1px solid #ccc;border-radius:8px;padding:12px;min-width:270px;flex:1}.small{font-size:.9em;color:#555}
table{border-collapse:collapse;width:100%;margin-bottom:28px}th,td{border:1px solid #ccc;padding:8px;text-align:left}
th{background:#f3f3f3}.images{display:flex;gap:16px;flex-wrap:wrap}.images figure{width:30%;min-width:250px;margin:0}
.images img{max-width:100%;border:1px solid #aaa}pre{background:#f7f7f7;padding:12px;white-space:pre-wrap}
.comparison{margin:12px 0}.comparison img{display:block;width:100%;max-width:1200px;height:auto}
.pixel-summary{padding:12px;background:#eef4fc;color:#17314c;font-weight:600}
.block-preview{overflow:hidden;position:relative;margin:4px 0}.block-preview img{position:absolute;max-width:none}
.pixel-table{overflow:auto}.pixel-table summary{cursor:pointer;font-weight:600;color:#164f85}
.pixel-table td{font-variant-numeric:tabular-nums}.pixel-table th{background:#17314c;color:white}
.pixel-crops{display:flex;gap:12px;padding:12px 0}.pixel-crops figure{margin:0;width:32%;min-width:130px}
.pixel-crops figure div{position:relative;overflow:hidden;margin:auto}.pixel-crops img{position:absolute;max-width:none;image-rendering:pixelated}
section{border-top:2px solid #ddd;margin-top:30px;padding-top:16px}"""
    high = sum(
        1
        for result in results
        if result.get("comparisonStatus") != "INVALID" and result["riskScore"] >= 70
    )
    checkpoint_invalid = sum(1 for result in results if result.get("comparisonStatus") == "INVALID")
    review = sum(1 for result in results if result.get("comparisonStatus") == "REVIEW")
    coverage_invalid = bool(coverage) and any(
        item.get("coverageStatus") != "COMPLETE_WITHIN_POLICY"
        for item in coverage.values()
    )
    provenance_invalid = bool(provenance) and not bool((provenance.get("validation") or {}).get("valid"))
    invalid = checkpoint_invalid + int(coverage_invalid) + int(provenance_invalid)
    if not invalid and not results:
        invalid = 1
    overall_status = "INVALID" if invalid else ("FAIL" if high else ("REVIEW" if review else "PASS"))
    total_checkpoints = sum(not result["checkpoint"].startswith("__") for result in results)
    valid_checkpoints = sum(
        1
        for result in results
        if not result["checkpoint"].startswith("__") and result.get("comparisonStatus") != "INVALID"
    )
    invalid_detail = (
        "One or more scenario or capture prerequisites failed."
        if installed_apps or design else
        "One or more provenance, baseline, execution, hierarchy, or automatic-coverage prerequisites failed. "
        "Do not interpret this run as an OS compatibility PASS."
    )
    banner = (
        f"<div class='banner-invalid'><b>INVALID comparison:</b> {invalid_detail}</div>"
        if invalid else ""
    )
    provenance_html = ""
    if provenance:
        cards = []
        for role in ("baseline", "candidate"):
            item = provenance.get(role) or {}
            if not item:
                continue
            market = "VERIFIED" if item.get("marketOriginVerified") else "NOT VERIFIED"
            app_v = item.get("appVersion") or "unknown"
            app_b = item.get("appBuild") or "unknown"
            cards.append(
                "<div class='coverage-card'>"
                f"<h3>{_e(role.upper())}</h3>"
                f"<p><b>Device:</b> {_e(item.get('manufacturer',''))} {_e(item.get('model',''))}<br>"
                f"<b>Device ID:</b> {_e(item.get('deviceIdMasked','<redacted>'))}<br>"
                f"<b>OS:</b> {_e(item.get('osVersion',''))}"
                + (f" / API {_e(item.get('apiLevel'))}" if item.get('apiLevel') else "")
                + f"<br><b>App ID:</b> {_e(item.get('appId',''))}<br>"
                f"<b>Build:</b> {_e(item.get('buildFingerprint') or 'Unavailable')}<br>"
                f"<b>Patch:</b> {_e(item.get('securityPatch') or 'Unavailable')}<br>"
                f"<b>Market app at preflight:</b> {_e(app_v)} (build {_e(app_b)})<br>"
                f"<b>Market origin:</b> {_e(market)}<br>"
                f"<b>Verification:</b> {_e(item.get('marketOriginMethod',''))}<br>"
                f"<b>Tool installed/replaced app:</b> {_e(item.get('toolInstalledApp', False))}</p>"
                "</div>"
            )
        validation = provenance.get("validation") or {}
        validation_text = "PASS" if validation.get("valid") else "INVALID"
        provenance_html = (
            "<h2>Market-build / real-device provenance</h2>"
            "<p>This mode uses applications already installed on physical devices. "
            "The tool does not sideload or replace the app under test.</p>"
            f"<p><b>Provenance gate:</b> {_e(validation_text)}"
            f" &nbsp; <b>Preflight version/build match:</b> {_e(validation.get('sameAppVersionAndBuild', False))}</p>"
            f"<p>Post-capture identity · {_e(json.dumps(validation.get('postCaptureIdentity', {})))}</p>"
            f"<p>Environment differences · {_e(json.dumps(validation.get('environmentDifferences', {})))}</p>"
            "<div class='coverage-grid'>" + "".join(cards) + "</div>"
        )

    coverage_html = ""
    if coverage:
        cards = []
        for platform_name, item in coverage.items():
            note = item.get("coverageNote") or ""
            mapped = item.get("mode") == "reviewed_screen_map"
            blocked_label = "Blocked controls" if mapped else "Blocked unsafe actions"
            frontier_label = "Unexplored controls" if mapped else "Actions truncated"
            frontier_count = item.get("unexploredActions" if mapped else "actionsTruncated", 0)
            cards.append(
                "<div class='coverage-card'>"
                f"<h3>{_e(platform_name.upper())}</h3>"
                f"<p><b>Discovery:</b> {_e(item.get('coverageStatus',''))}</p>"
                f"<p><b>Baseline screens discovered:</b> {int(item.get('discoveredBaselineScreens',0))}<br>"
                f"<b>Candidate screens reproduced:</b> {int(item.get('candidateScreensReproduced',0))}<br>"
                f"<b>Candidate path failures:</b> {int(item.get('candidatePathFailures',0))}<br>"
                f"<b>{blocked_label}:</b> {int(item.get('blockedUnsafeActions',0))}<br>"
                f"<b>Blocked inputs:</b> {int(item.get('blockedInputs',0))}<br>"
                f"<b>Candidate blocked inputs:</b> {int(item.get('candidateBlockedInputs',0))}<br>"
                f"<b>Baseline replay failures:</b> {int(item.get('baselineReplayFailures',0))}<br>"
                f"<b>{frontier_label}:</b> {int(frontier_count)}<br>"
                f"<b>Reset isolation:</b> {_e(item.get('resetIsolationStatus','UNKNOWN'))}</p>"
                f"<p class='small'>{_e(note)}</p>"
                "</div>"
            )
        coverage_html = (
            "<h2>Automatic discovery coverage</h2>"
            "<p>The crawler discovers UI states reachable from the launch state under the configured "
            "credentials, test data, depth/limit settings and safety policy. It must not be interpreted "
            "as proof that every hidden server- or feature-flag-driven state exists in the graph.</p>"
            "<div class='coverage-grid'>" + "".join(cards) + "</div>"
        )
    input_links = export_input_links(input_bundle, report_root)
    inputs_html = ""
    if input_links:
        files = "".join(f"<li><a href='{_image_href(path)}' download='{_e(name)}'>{_e(label)}</a></li>"
                        for label, name, path in input_links)
        inputs_html = f"<details id='input-files' open><summary>Input files ({len(input_links)})</summary><ul>{files}</ul></details>"
    title = f"{DISPLAY_NAME} — {title}"
    # Keep the logo self-contained when the report is moved away from the dashboard.
    mark = Path(__file__).resolve().parents[1] / "dashboard" / "mark.svg"
    try:
        logo = mark.read_text(encoding="utf-8")
    except OSError:
        logo = ""
    body = f"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<style>{css} h1 svg {{ width: 1.12em; height: 1.12em; vertical-align: -.18em; }}</style></head>
<body><h1><span aria-hidden="true">{logo}</span> {_e(project_name)} — {title}</h1>
{banner}
{provenance_html}
{coverage_html}
{scope}
<p><a href='test-details.pdf'>Open PDF test details</a></p>
{inputs_html}
<p><b>Overall status:</b> {_e(overall_status)} &nbsp; <b>Valid checkpoints:</b> {valid_checkpoints} &nbsp; <b>High/Critical:</b> {high} &nbsp; <b>Review:</b> {review} &nbsp; <b>Invalid:</b> {invalid}</p>
<table><thead><tr><th>Status</th><th>Risk</th><th>Severity</th><th>Platform</th><th>Scenario</th><th>Checkpoint</th><th>Reason</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>{''.join(details)}</body></html>"""
    write_text(report_root / "index.html", body)
    write_json(report_root / "comparison.json", results)
    summary = {
        "overallStatus": overall_status,
        "checkpoints": valid_checkpoints,
        "totalCheckpoints": total_checkpoints,
        "highRisk": high,
        "review": review,
        "invalid": invalid,
        "checkpointInvalid": checkpoint_invalid,
        "coverageInvalid": coverage_invalid,
        "provenanceInvalid": provenance_invalid,
        "report": str(report_root / "index.html"),
    }
    if installed_apps:
        summary["installedApps"] = installed_apps
    if run_details:
        summary["runDetails"] = run_details
    if input_bundle:
        summary["inputFiles"] = {"attached": len(input_bundle.files), "omitted": input_bundle.omitted}
    summary["pdfReport"] = str(write_pdf_report(
        report_root, title, project_name, results, summary, run_details=run_details,
        provenance=provenance, installed_apps=installed_apps, coverage=coverage, input_bundle=input_bundle,
    ))
    write_json(report_root / "summary.json", summary)
    return summary
