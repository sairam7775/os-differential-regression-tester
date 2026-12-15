"""Compare persisted checkpoints and render a local HTML/JSON report.

Inputs are per-device run summaries plus screenshot, hierarchy, and state files.
INVALID means comparison evidence is insufficient; FAIL means a scored candidate
regression. Current artifact-loading and baseline-assertion gaps are documented
in docs/BASELINE_ASSESSMENT.md. See docs/ARTIFACTS.md for persisted field meanings.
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

from osdiff import DISPLAY_NAME
from osdiff.fsutil import private_dir, private_file, write_json, write_text
from osdiff.pdf_report import design_capture_notes, write_pdf_report

DEFAULT_HIERARCHY_ATTRIBUTES = (
    "type", "class", "name", "label", "resource-id", "content-desc", "enabled", "clickable",
)
CAPTURES_DIR = "screen-captures"
COMPARISONS_DIR = "screen-comparisons"


def prepare_report_dir(report_root):
    """Create the private report and its two image export directories."""
    root = private_dir(report_root)
    private_dir(root / CAPTURES_DIR)
    private_dir(root / COMPARISONS_DIR)
    return root


def _load(path, default=None):
    """Load JSON or return default on any error; malformed evidence is currently hidden."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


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
        return Counter(), f"{type(exc).__name__}: {exc}"

    keys = cfg.get("hierarchyAttributes", DEFAULT_HIERARCHY_ATTRIBUTES)
    if len(root) == 0 and not any(root.get(key) for key in DEFAULT_HIERARCHY_ATTRIBUTES):
        return Counter(), "Hierarchy has no captured controls"
    counts = Counter()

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
        for child in list(element):
            walk(child, depth + 1, kind)

    walk(root)
    return counts, None


def hierarchy_result(a, b, cfg):
    """Return hierarchy validity and a multiset Jaccard difference ratio in the range 0..1.
    
    Default signatures omit Android text and iOS value. Empty hierarchy documents
    are capture failures, even when the screenshots look identical."""
    aa, error_a = _signature_counts(a, cfg)
    bb, error_b = _signature_counts(b, cfg)
    if error_a or error_b:
        return {
            "valid": False,
            "ratio": 0.0,
            "baselineError": error_a,
            "candidateError": error_b,
        }
    if not aa and not bb:
        return {"valid": True, "ratio": 0.0, "baselineError": None, "candidateError": None}
    keys = set(aa) | set(bb)
    intersection = sum(min(aa[key], bb[key]) for key in keys)
    union = sum(max(aa[key], bb[key]) for key in keys)
    return {
        "valid": True,
        "ratio": 1.0 - (intersection / max(1, union)),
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
            x2 = int((region["x"] + region["width"]) * width)
            y2 = int((region["y"] + region["height"]) * height)
        else:
            x1 = int(region["x"])
            y1 = int(region["y"])
            x2 = x1 + int(region["width"])
            y2 = y1 + int(region["height"])
        draw.rectangle((x1, y1, x2, y2), fill="black")
    return out


def _write_comparison_image(path, baseline, candidate, aligned_candidate, changed, regions, ratio, threshold,
                            labels):
    """Render the original views and the measured difference mask in a single PNG."""
    difference = ImageOps.grayscale(aligned_candidate).convert("RGB")
    ignored = ImageChops.invert(_mask_regions(Image.new("L", difference.size, 255), regions))
    difference.paste("#536278", mask=ignored)
    highlight = Image.new("RGB", difference.size, "#ca155b")
    difference.paste(Image.blend(difference, highlight, 0.73), mask=changed)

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
    canvas = Image.new("RGB", (width, top + panel_height + padding), "#eef2f7")
    draw = ImageDraw.Draw(canvas)
    title_font = ImageFont.load_default(size=scaled(24))
    label_font = ImageFont.load_default(size=scaled(16))
    draw.text((padding, scaled(14)), f"{ratio:.2%} of pixels changed", fill="#182c43", font=title_font)
    draw.rectangle((padding, scaled(52), padding + scaled(13), scaled(65)), fill="#ca155b")
    draw.text(
        (padding + scaled(20), scaled(49)), f"Change above threshold ({threshold})",
        fill="#182c43", font=label_font,
    )
    if regions:
        draw.rectangle((padding + scaled(300), scaled(52), padding + scaled(313), scaled(65)), fill="#536278")
        draw.text((padding + scaled(320), scaled(49)), "Ignored region", fill="#182c43", font=label_font)

    for index, (panel, label) in enumerate(zip(panels, labels)):
        left = padding + index * (panel_width + padding)
        center = left + panel_width // 2
        draw.text((center, scaled(89)), label, anchor="mt", fill="#182c43", font=label_font)
        x = center - panel.width // 2
        draw.rectangle((x - 1, top - 1, x + panel.width, top + panel.height), outline="#a5b1bf")
        canvas.paste(panel, (x, top))
    canvas.save(path)
    private_file(path)


def visual(base, cand, diff_out, cfg, platform, *, comparison_out=None, design_reference=False):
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

    regions = cfg.get("ignoreRegions", {}).get(platform, [])
    a = _mask_regions(original_a, regions)
    b = _mask_regions(resized_b, regions)

    # A small configurable blur dampens antialiasing/font rasterization noise between OSes
    # without removing meaningful layout changes.
    blur = float(cfg.get("visualBlurRadius", 0.6))
    if blur > 0:
        a_for_measurement = a.filter(ImageFilter.GaussianBlur(radius=blur))
        b_for_measurement = b.filter(ImageFilter.GaussianBlur(radius=blur))
    else:
        a_for_measurement = a
        b_for_measurement = b

    diff = ImageChops.difference(a_for_measurement, b_for_measurement)
    threshold = int(cfg.get("pixelThreshold", 18))
    total = original_a.size[0] * original_a.size[1]
    r, g, blue = diff.split()
    max_channel = ImageChops.lighter(ImageChops.lighter(r, g), blue)
    if design_reference and regions:
        included = _mask_regions(Image.new("L", a.size, 255), regions)
        total = included.histogram()[255]
        if total < a.width * a.height * .75:
            raise ValueError("Ignored regions cover more than 25% of the viewport.")
        max_channel = ImageChops.multiply(max_channel, included)
    histogram = max_channel.histogram()
    changed = sum(histogram[threshold + 1:])
    means = ImageStat.Stat(diff).mean
    delta = sum(means) / (3 * 255)

    # The display overlay uses the unblurred images so reviewers can see real pixels.
    display_diff = ImageChops.difference(a, b)
    mask = display_diff.convert("L").point(lambda value: 255 if value > threshold else 0)
    overlay = Image.new("RGB", original_a.size, (255, 0, 0))
    result = resized_b.copy()
    result.paste(overlay, (0, 0), mask=mask.point(lambda value: int(value * 0.45)))
    result.save(diff_out)

    if comparison_out is not None:
        changed_mask = max_channel.point(lambda value: 255 if value > threshold else 0)
        _write_comparison_image(
            comparison_out, original_a, original_b, resized_b, changed_mask,
            regions, changed / max(1, total), threshold,
            ("Figma frame", "App screenshot", "Detected differences") if design_reference
            else ("Baseline", "Candidate", "Detected differences"),
        )

    return {
        "changedPixelRatio": changed / max(1, total),
        "meanDifference": delta,
        "dimensionChanged": dimension_changed,
        "baselineSize": list(original_a.size),
        "candidateSize": list(original_b.size),
    }


def _behavior(baseline_state, candidate_state, cfg):
    """Compare baseline-passed assertions and common-prefix action status/timing.
    
    Failed baseline assertions and absent trailing candidate actions are not yet
    invalidated. Action indices are compared without verifying their identity."""
    out = []
    baseline_assertions = baseline_state.get("assertions", [])
    candidate_assertions = candidate_state.get("assertions", [])
    for index, baseline in enumerate(baseline_assertions):
        candidate = (
            candidate_assertions[index]
            if index < len(candidate_assertions)
            else {"passed": False, "message": "candidate assertion missing"}
        )
        if baseline.get("passed") and not candidate.get("passed"):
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
    for index in range(min(len(baseline_actions), len(candidate_actions))):
        baseline = baseline_actions[index]
        candidate = candidate_actions[index]
        if baseline.get("status") == "passed" and candidate.get("status") == "failed":
            out.append(
                {
                    "type": "action_failure",
                    "index": index,
                    "baseline": baseline,
                    "candidate": candidate,
                }
            )
        else:
            baseline_duration = float(baseline.get("durationSeconds", 0) or 0)
            candidate_duration = float(candidate.get("durationSeconds", 0) or 0)
            if (
                baseline_duration > 0
                and candidate_duration >= baseline_duration * factor
                and candidate_duration - baseline_duration >= extra
            ):
                out.append(
                    {
                        "type": "duration_regression",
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
    """Index run-summary entries by scenario; duplicate names overwrite earlier entries."""
    data = _load(path, []) or []
    return {entry.get("scenario"): entry for entry in data if entry.get("scenario")}


def _execution_results(results_root, platform):
    """Create execution-level INVALID/FAIL rows from run summaries.
    
    A baseline failure invalidates the experiment; candidate failure is a regression.
    Malformed or empty summaries currently need additional fail-closed validation."""
    base_path = Path(results_root) / platform / "baseline" / "run-summary.json"
    cand_path = Path(results_root) / platform / "candidate" / "run-summary.json"
    baseline = _summary_map(base_path)
    candidate = _summary_map(cand_path)
    output = []

    if not base_path.exists():
        output.append(
            {
                "platform": platform,
                "scenario": "__run__",
                "checkpoint": "__execution__",
                "comparisonStatus": "INVALID",
                "riskScore": 100,
                "severity": "Invalid",
                "reasons": ["baseline_run_summary_missing"],
                "behaviorRegressions": [],
                "hierarchyChangeRatio": 0.0,
                "visual": {},
                "missingBaseline": True,
                "missingCandidate": False,
            }
        )
        return output

    if not cand_path.exists():
        output.append(
            {
                "platform": platform,
                "scenario": "__run__",
                "checkpoint": "__execution__",
                "comparisonStatus": "INVALID",
                "riskScore": 100,
                "severity": "Invalid",
                "reasons": ["candidate_run_summary_missing"],
                "behaviorRegressions": [],
                "hierarchyChangeRatio": 0.0,
                "visual": {},
                "missingBaseline": False,
                "missingCandidate": True,
            }
        )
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
        if b.get("status") != "passed":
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
        if c.get("status") != "passed":
            capture_failure = c.get("captureFailedCheckpoint")
            reason = "candidate_evidence_unavailable" if capture_failure else "candidate_execution_failed"
            if c.get("blockedSystemUI"):
                reason = "candidate_system_ui_blocked"
            invalid = bool(capture_failure or c.get("blockedSystemUI"))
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
        return 98, ["checkpoint_missing_on_new_os"]
    if item["missingBaseline"]:
        return 60, ["baseline_coverage_missing"]
    score = 0
    reasons = []
    for behavior in item["behaviorRegressions"]:
        if behavior["type"] in ("assertion_regression", "action_failure"):
            score = max(score, 92)
            reasons.append(behavior["type"])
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
    output = _execution_results(results_root, platform)
    for row in output:
        if checkpoint := row.get("captureFailedCheckpoint"):
            capture_failures.setdefault((row["scenario"], checkpoint), []).extend(row["reasons"])

    checkpoint_keys = sorted(set(baseline) | set(candidate) | set(captures) | set(capture_failures))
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
        evidence_errors = list(capture_failures.get((scenario, checkpoint), []))
        if images:
            item["images"] = images
        if not baseline_dir and not candidate_dir:
            evidence_errors.append("checkpoint_state_missing")
        if baseline_dir and candidate_dir:
            baseline_state = _load(baseline_dir / "state.json", {}) or {}
            candidate_state = _load(candidate_dir / "state.json", {}) or {}
            item["behaviorRegressions"] = _behavior(
                baseline_state, candidate_state, cfg
            )
            hierarchy = hierarchy_result(
                baseline_dir / "source.xml", candidate_dir / "source.xml", cfg
            )
            item["hierarchyChangeRatio"] = hierarchy["ratio"]
            item["hierarchyValid"] = hierarchy["valid"]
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
                    )
                    private_file(diff_image)
                    images["diff"] = diff_image.relative_to(report_root).as_posix()
                    images["comparison"] = comparison_image.relative_to(report_root).as_posix()
                except (OSError, ValueError, Image.DecompressionBombError):
                    evidence_errors.append("comparison_image_unavailable")

        if evidence_errors:
            item.update(comparisonStatus="INVALID", riskScore=100, severity="Invalid")
            item.setdefault("reasons", []).extend(evidence_errors)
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


def write_report(report_root, results, project_name="Mobile App", coverage=None, provenance=None, *,
                 installed_apps=None, run_details=None):
    """Write HTML, PDF, and JSON with authoritative overall status.
    
    INVALID outranks FAIL, then REVIEW, then PASS. Supplied incomplete coverage or
    invalid provenance overrides scores; an empty results list alone is not validated.
    The current checkpoint count also includes invalid non-synthetic rows."""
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
                panels += f"<p><a href='{_image_href(images['comparison'])}'>Open combined comparison image</a></p>"
        visual_result = result.get("visual", {})
        if design:
            ratio = visual_result.get("changedPixelRatio")
            metrics = "" if ratio is None else f"<p><b>Changed pixels:</b> {ratio:.2%}</p>"
            execution = ""
        else:
            metrics = (
                f"<p><b>Changed pixels:</b> {visual_result.get('changedPixelRatio',0):.2%} &nbsp; "
                f"<b>Mean difference:</b> {visual_result.get('meanDifference',0):.3%} &nbsp; "
                f"<b>UI hierarchy change:</b> {result.get('hierarchyChangeRatio',0):.2%}</p>"
            )
            behavior_json = _e(json.dumps(result["behaviorRegressions"], indent=2))
            execution = f"<h3>Behavior / execution differences</h3><pre>{behavior_json}</pre>"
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
    overall_status = "INVALID" if invalid else ("FAIL" if high else ("REVIEW" if review else "PASS"))
    valid_checkpoints = sum(
        1
        for result in results
        if not result["checkpoint"].startswith("__")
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
                f"<b>Market app:</b> {_e(app_v)} (build {_e(app_b)})<br>"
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
            f" &nbsp; <b>Exact version/build match:</b> {_e(validation.get('sameAppVersionAndBuild', False))}</p>"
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
    title = f"{DISPLAY_NAME} — {title}"
    body = f"""<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<style>{css}</style></head><body><h1>{_e(project_name)} — {title}</h1>
{banner}
{provenance_html}
{coverage_html}
{scope}
<p><a href='test-details.pdf'>Open PDF test details</a></p>
<p><b>Overall status:</b> {_e(overall_status)} &nbsp; <b>Valid checkpoints:</b> {valid_checkpoints} &nbsp; <b>High/Critical:</b> {high} &nbsp; <b>Review:</b> {review} &nbsp; <b>Invalid:</b> {invalid}</p>
<table><thead><tr><th>Status</th><th>Risk</th><th>Severity</th><th>Platform</th><th>Scenario</th><th>Checkpoint</th><th>Reason</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>{''.join(details)}</body></html>"""
    write_text(report_root / "index.html", body)
    write_json(report_root / "comparison.json", results)
    summary = {
        "overallStatus": overall_status,
        "checkpoints": valid_checkpoints,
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
    summary["pdfReport"] = str(write_pdf_report(
        report_root, title, project_name, results, summary, run_details=run_details,
        provenance=provenance, installed_apps=installed_apps, coverage=coverage,
    ))
    write_json(report_root / "summary.json", summary)
    return summary
