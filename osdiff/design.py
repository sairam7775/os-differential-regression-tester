"""Compare verified app checkpoints with an approved local Figma export."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageCms

from osdiff import compare, layout_review, viewport
from osdiff.evidence import require_target
from osdiff.fsutil import private_dir, private_file, write_json
from osdiff.scenario_file import read_scenario
from osdiff.screen_map import validate_review
from osdiff.system_ui import is_system_step

_MAX_PIXELS = 16_000_000
_RUN_ID = re.compile(r"\d{8}-\d{6}-\d{6}-[0-9a-f]{8}-screen-map")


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


def _app_checkpoints(scenarios, platform):
    return {(scenario["name"], step["id"]) for scenario in scenarios for step in scenario["steps"]
            if step["type"] == "checkpoint" and not is_system_step(step)
            and platform in (step.get("platforms") or [platform])}


def load_manifest(path, scenarios, platform, *, issues=None):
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
    available = _app_checkpoints(scenarios, platform)
    frames = {}
    seen = set()
    for entry in entries:
        required = {"scenario", "checkpoint", "frame", "png"}
        optional = {"screenshotSize", "crop", "ignoreRegions", "maxChangedRatio"}
        if not isinstance(entry, dict) or not required <= entry.keys() or entry.keys() - required - optional:
            raise ValueError("A design frame needs scenario, checkpoint, frame, and png fields.")
        key = (_text(entry["scenario"], "scenario"), _text(entry["checkpoint"], "checkpoint"))
        if key not in available or key in seen:
            raise ValueError(f"Unknown or duplicate app checkpoint {key[0]} / {key[1]}.")
        seen.add(key)
        png = (path.parent / _text(entry["png"], "PNG path")).resolve()
        if not png.is_relative_to(path.parent.resolve()) or png.suffix.lower() != ".png" or not png.is_file():
            raise ValueError("Place each reference PNG alongside the manifest or in a subfolder.")
        budget = entry.get("maxChangedRatio", .005)
        if type(budget) not in (int, float) or not 0 <= budget <= .1:
            raise ValueError("maxChangedRatio must be between 0 and 0.1.")
        size = _procedure_reference_size(png, issues)
        if size is None:
            continue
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
            regions.append({"x": x1, "y": y1, "width": x2 - x1, "height": y2 - y1})
        frames[key] = {"name": _text(entry["frame"], "frame name"), "png": png, "size": size,
                       "screenshotSize": source_size, "crop": crop, "ignoreRegions": regions, "budget": budget}
    return revision, frames


def _procedure_reference_size(png, issues):
    try:
        return _reference_size(png)
    except (OSError, ValueError):
        if issues is None:
            raise
        issues[png] = "The reference could not be read as a supported static PNG."
        return None


def procedure_references(paths, scenarios, platform, *, manifest=None, revision=None, issues=None):
    """Read reference PNGs from a manifest or from checkpoint rows in explicit workbooks."""
    if manifest:
        return load_manifest(Path(manifest), scenarios, platform, issues=issues)
    label = _text(revision, "revision") if revision is not None else "Workbook references"
    frames = {}
    mapped = 0
    for path, scenario in zip(paths, scenarios, strict=True):
        workbook = Path(path).resolve()
        if workbook.suffix.lower() != ".xlsx" or "screenMap" in scenario:
            continue
        for checkpoint, value in scenario.get("workbookFigmaPngs", {}).items():
            png = (workbook.parent / Path(value).expanduser()).resolve()
            if not png.is_file():
                raise ValueError(f"{workbook.name} / {checkpoint}: Figma PNG file was not found.")
            mapped += 1
            size = _procedure_reference_size(png, issues)
            if size is not None:
                frames[scenario["name"], checkpoint] = _full_frame(png, png.stem, .005, [], size=size)
    if not 1 <= mapped <= 50:
        raise ValueError("Add 1–50 Figma PNG references to Excel checkpoint rows or select a design manifest.")
    return label, frames


def folder_references(folder, paths, scenarios, platform, *, manifest=None, revision=None):
    """Account for every PNG in a selected directory using existing app checkpoints."""
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError("Select a local folder containing the Figma PNGs.")
    pngs = sorted((path for path in folder.iterdir() if path.suffix.lower() == ".png" and path.is_file()),
                  key=lambda path: (path.name.casefold(), path.name))
    if not 1 <= len(pngs) <= 50:
        raise ValueError("Put 1–50 PNGs directly in the Figma folder.")
    if any(path.is_symlink() for path in pngs):
        raise ValueError("Use PNG files stored directly in the Figma folder.")

    available = _app_checkpoints(scenarios, platform)
    if manifest or any(scenario.get("workbookFigmaPngs") for scenario in scenarios):
        errors = {}
        label, frames = procedure_references(paths, scenarios, platform, manifest=manifest, revision=revision,
                                             issues=errors)
        assigned = {frame["png"] for frame in frames.values()} | errors.keys()
        if assigned - set(pngs):
            raise ValueError("Point each mapped reference to a PNG directly in the selected Figma folder.")
        if frames.keys() - available:
            raise ValueError("Map folder PNGs to app checkpoints for the selected platform.")
        issues = [(path.name, reason) for path, reason in errors.items()]
        issues.extend((path.name, "No procedure checkpoint is mapped to this PNG.")
                      for path in pngs if path not in assigned)
        return label, frames, issues

    label = _text(revision, "design revision") if revision is not None else "Folder references"
    checkpoints = defaultdict(list)
    for key in available:
        checkpoints[key[1].casefold()].append(key)
    counts = Counter(path.stem.casefold() for path in pngs)
    frames, issues = {}, []
    for path in pngs:
        stem = path.stem.casefold()
        matches = checkpoints[stem]
        if len(matches) != 1 or counts[stem] != 1:
            issues.append((path.name, "No unique checkpoint matches the filename. Map it in Excel or a manifest."))
            continue
        try:
            frames[matches[0]] = _full_frame(path, path.stem, .005, [])
        except (OSError, ValueError):
            issues.append((path.name, "The reference could not be read as a supported static PNG."))
    return label, frames, issues


def _approved_map(path, platform, app_id):
    scenario = read_scenario(path)
    validate_review(scenario)
    mapping = scenario.get("screenMap") or {}
    if mapping.get("platform") != platform or mapping.get("appId") != app_id:
        raise ValueError("Choose an approved screen map for this app and platform.")
    return scenario


def named_screens(scenario):
    checkpoints = {step["id"] for step in scenario["steps"] if step["type"] == "checkpoint"
                   and step.get("mappedScreen") == step["id"]}
    return [screen for screen in scenario["screenMap"]["screens"] if screen["id"] in checkpoints]


def approved_screens(root, platform, app_id):
    """Offer replayable screen names and routes from maps approved on this host."""
    runs = (root / "runs").resolve()
    targets = []
    for path in sorted(runs.glob("*/mapping/approved-scenario.json"), reverse=True):
        run_id = path.parent.parent.name
        if not _RUN_ID.fullmatch(run_id) or not path.resolve().is_relative_to(runs):
            continue
        try:
            scenario = _approved_map(path, platform, app_id)
            screens = named_screens(scenario)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        targets.extend({"run": run_id, "id": screen["id"], "name": screen.get("title") or screen["id"],
                        "route": " → ".join(step["label"] for step in screen.get("path", []))}
                       for screen in screens)
    return targets


def approved_map_path(root, run_id):
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("Choose a screen from an approved map.")
    runs = (root / "runs").resolve()
    path = (runs / run_id / "mapping" / "approved-scenario.json").resolve()
    if not path.is_relative_to(runs) or not path.is_file():
        raise ValueError("The approved map is unavailable. Refresh the screen list.")
    return path


def direct_reference(png, revision, name, platform, app_id, *, screen_map=None, budget=.005,
                     ignore_top=0, ignore_bottom=0):
    """Pair one local PNG with an approved journey or the operator's already-open screen."""
    name = _text(name, "screen name")
    revision = _text(revision, "revision")
    if type(budget) not in (int, float) or not 0 <= budget <= .1:
        raise ValueError("maxChangedRatio must be between 0 and 0.1.")
    scenario, screen_id = {"name": "open-screen"}, "current"
    if screen_map:
        scenario = _approved_map(screen_map, platform, app_id)
        screens = named_screens(scenario)
        matches = [screen for screen in screens if screen["id"] == name]
        if not matches:
            matches = [screen for screen in screens if (screen.get("title") or "").casefold() == name.casefold()]
        if len(matches) != 1:
            raise ValueError("Choose a unique screen name or ID from the approved map.")
        screen_id = matches[0]["id"]
        name = matches[0].get("title") or screen_id
    if png.suffix.lower() != ".png" or not png.is_file():
        raise ValueError("Select a local Figma PNG.")
    size = _reference_size(png)
    if (any(type(value) is not int or value < 0 for value in (ignore_top, ignore_bottom))
            or ignore_top + ignore_bottom > size[1] / 4):
        raise ValueError("Top and bottom ignored strips must cover at most 25% of the frame height.")
    regions = [{"x": 0, "y": y, "width": size[0], "height": height}
               for y, height in ((0, ignore_top), (size[1] - ignore_bottom, ignore_bottom)) if height]
    frame = _full_frame(png, name, budget, regions, size=size)
    return revision, {(scenario["name"], screen_id): frame}, scenario


def _full_frame(png, name, budget, regions, *, size=None):
    size = size or _reference_size(png)
    return {"name": name, "png": png, "size": size, "screenshotSize": size, "crop": (0, 0, *size),
            "ignoreRegions": regions, "budget": budget}


def _reference_size(png):
    try:
        with Image.open(png) as reference:
            if reference.format != "PNG" or reference.width * reference.height > _MAX_PIXELS or reference.is_animated:
                raise ValueError("Use a static PNG of at most 16 megapixels.")
            return reference.size
    except Image.DecompressionBombError as exc:
        raise ValueError("Use a static PNG of at most 16 megapixels.") from exc


def viewport_density(viewport, density, platform, server, *, current=False):
    if viewport not in {"native", "match"}:
        raise ValueError("Choose the device viewport or Match Figma.")
    if viewport == "match" and (platform != "android" or current or
                                urlsplit(server).hostname not in {"127.0.0.1", "localhost", "::1"}):
        raise ValueError("Match Figma needs local Android and a scenario or approved screen route.")
    if density is None:
        return None
    if viewport != "match" or not re.fullmatch(r"[0-9]{2,4}", str(density)) or not 72 <= int(density) <= 1000:
        raise ValueError("Use a density of 72–1000 dpi with Match Figma.")
    return int(density)


def reference_id(path):
    """Identify an export by its local path, independently of content verification."""
    return hashlib.sha256(str(Path(path).resolve()).encode("utf-8", "surrogatepass")).hexdigest()


def manual_images(source):
    """Read a local PNG or a directory of exports before any device changes."""
    source = Path(source).resolve()
    files = (sorted((p for p in source.iterdir() if p.suffix.lower() == ".png"), key=lambda p: p.name.casefold())
             if source.is_dir() else [source])
    if not 1 <= len(files) <= 50:
        raise ValueError("Choose a PNG or a folder with 1–50 PNG files.")
    result = []
    for path in files:
        if path.is_symlink() or path.suffix.lower() != ".png" or not path.is_file():
            raise ValueError("Select local Figma PNG files.")
        size = _reference_size(path)
        with Image.open(path) as image:
            dpi = image.info.get("dpi", (0, 0))
            image.verify()
        scale = re.search(r"@([1-6](?:\.\d+)?)x$", path.stem, re.I)
        hint = None
        if scale:
            hint = round(float(scale[1]) * 160)
        elif dpi and all(abs(axis - round(dpi[0] / 72) * 72) < .1 for axis in dpi) and 2 <= round(dpi[0] / 72) <= 4:
            # Some Figma exports encode a multiple of 72 dpi. This is a hint, not Android DPI.
            hint = round(dpi[0] / 72) * 160
        result.append({"referenceId": reference_id(path), "referenceDigest": hashlib.sha256(path.read_bytes()).hexdigest(),
                       "png": str(path), "name": path.stem, "size": list(size), "densityHint": hint})
    return result


def manual_preview(path, expected_digest):
    """Render only the selected PNG, without metadata or a persistent thumbnail."""
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_digest:
        raise ValueError("The Figma PNG changed. Reload the designs before capturing.")
    _reference_size(BytesIO(data))
    with Image.open(BytesIO(data)) as source:
        image = source.convert("RGBA")
        image.thumbnail((680, 880), Image.Resampling.LANCZOS)
        image.info.clear()
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


def _wm(serial, field, *values):
    from osdiff import market

    try:
        return market._adb(serial, "shell", "wm", field, *values).strip()
    except (RuntimeError, OSError) as exc:
        raise RuntimeError(f"Could not query or set Android display {field}.") from exc


def _display_value(serial, field):
    pattern = r"[0-9]+x[0-9]+" if field == "size" else r"[0-9]+"
    output = _wm(serial, field)
    physical = re.search(rf"^Physical {field}: ({pattern})$", output, re.M)
    override = re.search(rf"^Override {field}: ({pattern})$", output, re.M)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    expected = [m[0] for m in (physical, override) if m]
    if not physical or lines != expected:
        raise RuntimeError(f"Could not verify the original Android display {field}.")
    return physical[1], override[1] if override else None


def current_display(serial):
    return {field: override or physical for field in ("size", "density")
            for physical, override in [_display_value(serial, field)]}


def manual_density(serial, image, override):
    display = current_display(serial)
    width, height = map(int, display["size"].split("x"))
    w, h = image["size"]
    if (width > height) != (w > h):
        raise ValueError("Use a PNG with the same orientation as the Android device's natural display.")
    if override is not None:
        density, source = override, "manual override"
    elif image["densityHint"]:
        density, source = image["densityHint"], "estimated from export scale"
    else:
        density, source = round(int(display["density"]) * w / width), "preserving the current logical width"
    if not 72 <= density <= 1000 or min(w, h) * 160 / density < 200 or max(w, h) > 8192:
        raise ValueError("The estimated viewport is outside the supported range. Check the PNG scale or set Android dpi.")
    return density, source


def _journal(serial):
    key = hashlib.sha256(serial.encode()).hexdigest()
    return Path(__file__).resolve().parents[1] / "runs" / ".display-recovery" / (key + ".json")


def recover_display(serial):
    journal = _journal(serial)
    if not journal.exists():
        return
    try:
        state = json.loads(journal.read_text())
        original, requested, modified = state["original"], state["requested"], state["modified"]
        patterns = {"size": r"[0-9]+x[0-9]+", "density": r"[0-9]+"}
        if (not isinstance(original, dict) or original.keys() != patterns.keys()
                or not isinstance(requested, dict) or not requested.keys() <= patterns.keys()
                or not isinstance(modified, list) or not modified or len(set(modified)) != len(modified)
                or not set(modified) <= requested.keys()):
            raise ValueError
        for field, pattern in patterns.items():
            physical, override = original[field]
            if (not re.fullmatch(pattern, physical) or
                    override is not None and not re.fullmatch(pattern, override) or
                    field in requested and not re.fullmatch(pattern, requested[field])):
                raise ValueError
            original[field] = physical, override
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise RuntimeError("Invalid display recovery record. Verify the saved overrides before preparing again.") from exc
    for field, original in state["original"].items():
        current = _display_value(serial, field)
        if current != original and (field not in modified or current != (original[0], requested[field])):
            raise RuntimeError("Display changed outside the interrupted run. Check the saved display recovery record.")
    restore_display(serial, state)


def restore_display(serial, evidence):
    failures = []
    for field in reversed(evidence["modified"]):
        try:
            _wm(serial, field, evidence["original"][field][1] or "reset")
        except RuntimeError:
            failures.append(field)
    for field, before in evidence["original"].items():
        try:
            if _display_value(serial, field) != before:
                failures.append(field)
        except RuntimeError:
            failures.append(field)
    if failures:
        raise RuntimeError("Android display restoration could not be verified for " + ", ".join(sorted(set(failures))))
    evidence["restored"] = True
    if evidence.get("modified"):
        _journal(serial).unlink(missing_ok=True)


@contextmanager
def android_viewport(serial, size, density, evidence):
    """Change the selected Android display and resume with the previous overrides in place."""
    if min(size) < 200:
        raise ValueError("Android display dimensions must be at least 200 pixels.")
    recover_display(serial)
    before = {field: _display_value(serial, field) for field in ("size", "density")}
    desired = {"size": f"{size[0]}x{size[1]}"}
    if density is not None:
        desired["density"] = str(density)
    modified = []
    evidence.update(requested=desired, original=before, modified=modified, restored=False)
    try:
        for field, value in desired.items():
            physical, override = before[field]
            if value != (override or physical):
                modified.append(field)
                journal = _journal(serial)
                private_dir(journal.parent)
                temporary = journal.with_suffix(".tmp")
                write_json(temporary, evidence)
                temporary.replace(journal)
                _wm(serial, field, value)
            observed = _display_value(serial, field)
            if (observed[1] or observed[0]) != value:
                raise RuntimeError(f"Android did not apply the requested display {field}.")
        evidence["applied"] = {field: override or physical for field in before
                               for physical, override in (_display_value(serial, field),)}
        yield
    finally:
        restore_display(serial, evidence)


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


def stage_references(frames, report_root, *, issues=None):
    """Keep the exact reference used by each measurement in the private run."""
    staged = {}
    for index, (key, frame) in enumerate(frames.items(), 1):
        path = report_root / compare.CAPTURES_DIR / f"{index:03d}-figma.png"
        try:
            data = Path(frame["png"]).read_bytes()
            if frame.get("referenceDigest") and hashlib.sha256(data).hexdigest() != frame["referenceDigest"]:
                raise ValueError("Figma PNG changed after approval. Review the new reference.")
            _save_srgb(BytesIO(data), path)
            with Image.open(path) as reference:
                if reference.size != frame["size"]:
                    raise ValueError(f"The export for {key[1]} changed after validation.")
        except (OSError, ValueError, ImageCms.PyCMSError, Image.DecompressionBombError) as exc:
            if issues is None:
                raise
            message = str(exc) if isinstance(exc, ValueError) else "The reference PNG could not be read or normalized."
            issues.append((frame["png"].name, message))
            path.unlink(missing_ok=True)
            continue
        staged[key] = {**frame, "reference": path, "digest": hashlib.sha256(path.read_bytes()).hexdigest()}
    return staged


def manual_references(rows, revision, platform, app_id, *, budget=.005, ignore_top=0, ignore_bottom=0,
                      review_layout=False):
    """Validate a reviewed set of named, already captured screens before reporting."""
    import unicodedata

    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        raise ValueError("Capture between 1 and 50 screens.")
    frames, names, captures = {}, set(), set()
    for index, row in enumerate(rows, 1):
        name = _text(row["name"], "screen name")
        key = unicodedata.normalize("NFC", name).casefold()
        if key in names or row["capture"] in captures:
            raise ValueError("Use a unique name and capture for each screen.")
        names.add(key)
        captures.add(row["capture"])
        if row["target"] != rows[0]["target"] or row["target"].get("appId") != app_id or row["target"].get("platform") != platform:
            raise ValueError("The app, build or device details changed. Recapture the affected screens.")
        revision, single, _ = direct_reference(Path(row["png"]), revision, name, platform, app_id,
                                              budget=budget, ignore_top=ignore_top, ignore_bottom=ignore_bottom)
        require_target(row["target"])
        frame = next(iter(single.values()))
        digest = hashlib.sha256(Path(row["png"]).read_bytes()).hexdigest()
        if digest != row.get("referenceDigest"):
            raise ValueError("Figma PNG changed. Select and review it again before comparing.")
        frame["referenceDigest"] = digest
        if tuple(row["size"]) != frame["size"] and not review_layout:
            w, h = row["size"]
            raise ValueError(f"{name} was captured at {w} × {h}. Choose a Figma PNG of that size.")
        frames["manual", f"screen_{index:03d}"] = frame
    return revision, frames


def apply_comparison_options(frames, cfg):
    """Validate dashboard exclusions against each actual reference before any device actions."""
    import unicodedata

    if cfg.get("systemBars", "auto") not in ("auto", "include", "manual"):
        raise ValueError("Choose a valid system bar setting.")
    known = cfg.get("knownDifferences", [])
    if not isinstance(known, list) or any(item not in ("language", "theme", "printer", "media") for item in known):
        raise ValueError("Choose known setup differences from the checklist.")
    exclusions = cfg.get("dynamicRegions", [])
    if not isinstance(exclusions, list) or len(exclusions) > 20:
        raise ValueError("Enter at most 20 dynamic areas.")
    for item in exclusions:
        if not isinstance(item, dict) or not isinstance(item.get("file", ""), str):
            raise ValueError("Specify a PNG filename or leave it blank for all screens.")
        name = unicodedata.normalize("NFC", item.get("file", "").strip())
        matches = [frame for frame in frames.values()
                   if not name or unicodedata.normalize("NFC", frame["png"].name) == name]
        if not matches:
            raise ValueError("No selected design matches the dynamic area for " + name)
        x, y, width, height = _integers(item.get("box"), 4, "Dynamic area")
        for frame in matches:
            _crop([x, y, x+width, y+height], frame["size"], "Dynamic area on " + frame["png"].name)
            box = dict(x=x, y=y, width=width, height=height)
            if box not in frame["ignoreRegions"]:
                frame["ignoreRegions"].append(box)
    for frame in frames.values():
        if frame.get("ignoreRegions"):
            canvas = Image.new("L", frame["size"], 255)
            if compare._mask_regions(canvas, frame["ignoreRegions"]).histogram()[0] > canvas.width*canvas.height*.25:
                raise ValueError("Ignored areas cover more than 25% of " + frame["png"].name)


def stage_manual(rows, output):
    """Copy only the reviewed, verified bytes. Never navigate or recapture here."""
    captured = []
    for index, row in enumerate(rows, 1):
        checkpoint = f"screen_{index:03d}"
        data = Path(row["capture"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != row["digest"]:
            raise ValueError("Saved capture changed. Retake " + row["name"] + ".")
        path = output / "manual" / checkpoint / "screen.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        private_file(path)
        write_json(path.parent / "state.json", {"systemInsets": row.get("systemInsets")})
        captured.append(checkpoint)
    write_json(output / "run-summary.json", [{"scenario": "manual", "status": "passed",
                                              "checkpointsCaptured": captured}])
    write_json(output / "manual" / "screens.json", [
        {"checkpoint": checkpoint, "name": row["name"], "reference": Path(row["png"]).name,
         "capturedAt": row["capturedAt"], "sha256": row["digest"], "referenceSha256": row["referenceDigest"]}
        for checkpoint, row in zip(captured, rows)
    ])


def capture_open_screen(server, runtime, platform, app_id, output, inspect_session):
    """Verify and capture the current app screen without activation or navigation."""
    import os

    from osdiff import installed, live_screen_map, runner, screen_map

    secrets = [runtime["udid"], *(os.getenv(name) for name in runtime["sensitiveEnvNames"])]
    output.mkdir(parents=True, exist_ok=True)
    run = {"scenario": "open-screen", "status": "failed", "checkpointsCaptured": []}
    driver = runner.webdriver.Remote(server, options=runner._options(
        {**runtime, "keepAppOpen": True, "skipUnlock": True}, platform,
    ))
    try:
        inspect_session(driver)
        masks = runtime["sensitiveRegions"].get(platform, [])
        observer = live_screen_map.OpenScreenMap(driver, platform, app_id, output, runtime["screenMapPolicy"],
                                                secrets, masks, lambda _: None, None)
        current = observer._snapshot("Open target screen")

        def confirm():
            if observer._snapshot("Open target screen").fingerprint != current.fingerprint:
                raise screen_map.MappingBlocked("The app screen changed during capture.")

        runner._save_verified_screenshot(driver, output / "open-screen/current/screen.png", masks,
                                         confirm=confirm, strict=True)
        screen = output / "open-screen/current/screen.png"
        run["systemInsets"] = viewport.capture(driver, platform, runtime["udid"], screen)
        write_json(screen.parent / "state.json", {"systemInsets": run["systemInsets"]})
        inspect_session(driver)
        run.update(status="passed", checkpointsCaptured=["current"])
    except screen_map.MappingBlocked as exc:
        run["captureError"] = str(exc)
    finally:
        cleanup = installed._close_session(driver)
    write_json(output / "run-summary.json", [run])
    return cleanup


def _layout_pages(reference, candidate, report_root, index, metrics):
    area = metrics["comparisonArea"]
    with Image.open(reference) as design, Image.open(candidate) as capture:
        a, b = design.convert("RGB"), capture.convert("RGB")
    mask = None
    if area["regions"]:
        mask = compare._mask_regions(Image.new("L", b.size, 255), area["regions"])
    layout = layout_review.analyze(a, b, mask if a.size == b.size else None, mask)
    layout_review.add_pixel_fallback(layout, metrics.get("pixelAnalysis", {}).get("regions"))
    pages = layout_review.render(a, b, layout, report_root / compare.COMPARISONS_DIR, f"{index:03d}")
    layout["pages"] = [page.relative_to(report_root).as_posix() for page in pages]
    return layout


def evaluate(output, report_root, platform, frames, comparison_cfg, *, by_viewport=False):
    """Score only captured checkpoints with successful scenario execution."""
    runs_by_output = {}
    results = []
    for index, ((scenario, checkpoint), frame) in enumerate(frames.items(), 1):
        source = output / viewport_name(frame["screenshotSize"]) if by_viewport else output
        if source not in runs_by_output:
            runs_by_output[source] = compare._summary_map(source / "run-summary.json") or {}
        reference = frame["reference"]
        row = {"platform": platform, "scenario": scenario, "checkpoint": checkpoint,
               "comparisonStatus": "INVALID", "riskScore": 100, "severity": "Invalid",
               "behaviorRegressions": [], "images": {"baseline": reference.relative_to(report_root).as_posix()},
               "designFrame": {"name": frame["name"], "file": frame["png"].name, "sha256": frame["digest"],
                               "maxChangedRatio": frame["budget"], "screenshotSize": frame["screenshotSize"],
                               "crop": frame["crop"], "ignoreRegions": frame["ignoreRegions"]}}
        results.append(row)
        context = f"Figma frame {frame['name']} ({frame['png'].name}) · limit {frame['budget']:.2%}"
        run = runs_by_output[source].get(scenario, {})
        if not run or compare._execution_failed(run) or checkpoint not in run.get("checkpointsCaptured", []):
            row["reasons"] = [context, run.get("captureError") or "Scenario failed or checkpoint capture was unavailable."]
            continue
        capture = source / scenario / checkpoint / "screen.png"
        candidate = report_root / compare.CAPTURES_DIR / f"{index:03d}-app.png"
        combined = report_root / compare.COMPARISONS_DIR / f"{index:03d}-comparison.png"
        diff = report_root / compare.COMPARISONS_DIR / f"{index:03d}-diff.png"
        try:
            with Image.open(capture) as image:
                size = image.size
            mismatch = size != frame["screenshotSize"]
            full = frame["size"] == frame["screenshotSize"] and tuple(frame["crop"]) == (0, 0, *frame["size"])
            if mismatch and (not comparison_cfg.get("reviewLayout") or not full or by_viewport):
                row["reasons"] = [context, f"Expected screenshot size {frame['screenshotSize']}. Captured {size}."]
                continue
            if mismatch and frame["ignoreRegions"]:
                raise ValueError("Unequal sizes cannot map explicit exclusions. Use matching sizes or remove the exclusions.")
            _save_srgb(capture, candidate, crop=None if mismatch else frame["crop"])
            row["images"]["candidate"] = candidate.relative_to(report_root).as_posix()
            cfg = {**comparison_cfg, "ignoreRegions": {platform: frame["ignoreRegions"]}}
            insets = [viewport.saved(capture.parent)]
            if mismatch:
                _, area = viewport.comparison_masks(cfg, platform, [size], insets, design=True)
                area["review"] = ["Different screen sizes. Layout review only. No pixel score."]
                area["review"].extend("Reported setup difference · " + name for name in cfg.get("knownDifferences", []))
                metrics = {"baselineSize": list(frame["size"]), "candidateSize": list(size),
                           "dimensionChanged": True, "comparisonArea": area}
            else:
                metrics = compare.visual(reference, candidate, diff, cfg, platform,
                                         comparison_out=combined, design_reference=True,
                                         capture_insets=insets, crop=frame["crop"], capture_size=size)
                private_file(diff)
            metrics["layoutReview"] = _layout_pages(reference, candidate, report_root, index, metrics)
            if mismatch:
                row.update(visual=metrics, comparisonStatus="REVIEW", riskScore=50, severity="Medium",
                           reasons=[f"Figma frame {frame['name']} ({frame['png'].name})", *area["review"], *area["notes"]])
                continue
        except ValueError as exc:
            row["reasons"] = [context, str(exc)]
            continue
        except (OSError, ImageCms.PyCMSError, Image.DecompressionBombError):
            row["reasons"] = [context, "The checkpoint PNG could not be read or converted to sRGB."]
            continue
        row["images"].update(diff=diff.relative_to(report_root).as_posix(),
                             comparison=combined.relative_to(report_root).as_posix())
        failed = metrics["changedPixelRatio"] > frame["budget"]
        review = metrics["comparisonArea"]["review"]
        verdict = "FAIL" if failed else "PASS"
        if failed:
            status, risk, severity = "FAIL", 70, "High"
        elif review:
            status, risk, severity = "REVIEW", 50, "Medium"
        else:
            status, risk, severity = "PASS", 0, "Low"
        row.update(visual=metrics, pixelVerdict=verdict, comparisonStatus=status,
                   riskScore=risk, severity=severity,
                   reasons=[context, "Pixel comparison " + verdict, *review])
    return results


def viewport_name(size):
    return f"{size[0]}x{size[1]}"
