"""Measure system UI on the capture device and convert it into comparison coordinates."""

import json
import re
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
from selenium.common.exceptions import WebDriverException

from osdiff import devices


def _record(size, edges, source):
    width, height = size
    left, top, right, bottom = edges
    if (any(type(v) is not int or v < 0 for v in (*size, *edges)) or not width or not height
            or (left + right) > width / 4 or (top + bottom) > height / 4):
        return None
    return {"size": list(size), "edges": list(edges), "source": source}


def android_insets(text, size):
    """Read the default display's current InsetsState, excluding stale controls and other displays."""
    displays = re.split(r"(?m)^\s*Display: mDisplayId=(\d+)\b", text)
    display = next((block for key, block in zip(displays[1::2], displays[2::2]) if key == "0"), "")
    frame = re.search(r"mDisplayFrame=Rect\(0, ?0 - (\d+), ?(\d+)\)", display)
    if not frame or tuple(map(int, frame.groups())) != tuple(size):
        return None
    width, height = size
    left = top = right = bottom = 0
    found = set()
    for line in display[frame.end():].splitlines():
        if "mDisplayFrame=" in line:
            break
        match = re.match(r"\s*InsetsSource\b.*?type=(statusBars|navigationBars) "
                         r"frame=\[(\d+),(\d+)\]\[(\d+),(\d+)\] visible=(true|false)", line)
        if not match:
            continue
        found.add(match[1])
        if match[6] == "false":
            continue
        x, y, r, b = map(int, match.groups()[1:5])
        if not (0 <= x < r <= width and 0 <= y < b <= height):
            return None
        if x == 0 and r == width and y == 0:
            top = max(top, b)
        elif x == 0 and r == width and b == height:
            bottom = max(bottom, height-y)
        elif y == 0 and b == height and x == 0:
            left = max(left, r)
        elif y == 0 and b == height and r == width:
            right = max(right, width-x)
        else:
            return None
    if found != {"statusBars", "navigationBars"}:
        return None
    return _record(size, (left, top, right, bottom), "Android InsetsState")


def capture(driver, platform, serial, screenshot):
    """Optional evidence only. Never store a window dump, device ID or unscaled iOS coordinates."""
    try:
        with Image.open(screenshot) as image:
            size = image.size
        if platform == "android" and serial and (adb := devices.adb_path()):
            dump = devices._run([adb, "-s", serial, "shell", "dumpsys", "window", "displays"], timeout=4)
            return android_insets(dump, size)
        if platform == "ios":
            rect = driver.execute_script("mobile: viewportRect")
            if (isinstance(rect, dict) and rect["left"] == 0 and rect["width"] == size[0]
                    and rect["top"] + rect["height"] == size[1]):
                return _record(size, (0, rect["top"], 0, 0), "iOS status bar only")
    except (OSError, RuntimeError, TypeError, KeyError, AttributeError, ValueError, WebDriverException):
        pass
    return None


def saved(folder):
    try:
        return json.loads((Path(folder) / "state.json").read_text(encoding="utf-8")).get("systemInsets")
    except (OSError, ValueError, AttributeError):
        return None


def regions(record, size, crop=None):
    """Intersect bars with the actual crop. An empty list means verified zero overlap."""
    if not isinstance(record, dict) or record.get("size") != list(size) or not isinstance(record.get("source"), str):
        return None
    edges = record.get("edges")
    if not isinstance(edges, list) or len(edges) != 4 or not _record(size, edges, ""):
        return None
    w, h = size
    left, top, right, bottom = edges
    x, y, r, b = crop or (0, 0, w, h)
    boxes = [(0, 0, left, h), (0, 0, w, top), (w-right, 0, w, h), (0, h-bottom, w, h)]
    result = []
    for x1, y1, x2, y2 in boxes:
        u, v, s, t = max(x, x1), max(y, y1), min(r, x2), min(b, y2)
        if s > u and t > v:
            result.append(dict(x=u-x, y=v-y, width=s-u, height=t-v))
    return result


def comparison_masks(cfg, platform, sizes, evidence, *, design=False, crop=None):
    """Keep explicit masks. Use the union of verified system bars for two app captures."""
    mode = cfg.get("systemBars", "auto")
    if mode not in ("auto", "include", "manual"):
        raise ValueError("Choose automatic, included or manual system bars.")
    explicit = cfg.get("ignoreRegions", {}).get(platform, [])
    info = {"mode": mode, "measured": False, "notes": []}
    masks = list(explicit)
    if mode == "auto":
        measured = [regions(record, size, crop) for record, size in zip(evidence, sizes)]
        if len(measured) == len(sizes) and all(m is not None for m in measured) and len(set(map(tuple, sizes))) == 1:
            info.update(measured=True, insets=evidence)
            for boxes in measured:
                masks.extend(box for box in boxes if box not in masks)
            if platform == "ios":
                info["notes"].append("iOS reports the status bar only. Check the home indicator separately.")
        else:
            if not design:
                masks.extend(cfg.get("fallbackIgnoreRegions", {}).get(platform, []))
            info["notes"].append("System bar bounds unavailable or incompatible. Only configured masks apply.")
    info["regions"] = masks
    return masks, info


def _side_margin(image):
    """Look for symmetric, near-black pillarboxing in the middle half of the frame."""
    w, h = image.size
    if min(w, h) < 160:
        return 0
    band = image.crop((0, h//4, w, h*3//4)).convert("L")
    box = band.point(lambda v: 255 if v > 12 else 0).getbbox()
    if not box:
        return 0
    left, right = box[0], w-box[2]
    return min(left, right) if abs(left-right) <= 3 and .035*w <= left <= .23*w else 0


def _projection_shift(a, b, vertical):
    """Find a distinct translation shared by the strongest edges along an axis."""
    length = a.height if vertical else a.width
    radius = min(48, length//12)
    if radius < 3:
        return 0
    def profile(image):
        w, h = image.size
        x, y = (0, 1) if vertical else (1, 0)
        edges = ImageChops.difference(image.crop((x, y, w, h)), image.crop((0, 0, w-x, h-y)))
        return edges.resize((1, h-1) if vertical else (w-1, 1), Image.Resampling.BOX).tobytes()
    original, observed = profile(a), profile(b)
    # Compare identical support at every offset. Avoid a translation on flat or repetitive screens.
    center = original[radius:-radius]
    if max(center, default=0) < 12:
        return 0
    scores = []
    for shift in range(-radius, radius+1):
        moved = observed[radius+shift:radius+shift+len(center)]
        denom = sum(center) + sum(moved)
        scores.append((2*sum(min(u, v) for u, v in zip(center, moved))/denom, shift))
    best, offset = max(scores)
    if (best < .52 or best - scores[radius][0] < .12 or
            max(score for score, shift in scores if abs(shift-offset) > 2) > best-.055):
        return 0
    return offset


def _media_difference(before, after, included):
    """Look for widespread changes to textured color content, never auto-mask it."""
    if min(before.size) < 160:
        return False
    # A compact grid keeps this independent of the screenshot resolution.
    thumbs = [im.resize((240, 400), Image.Resampling.BOX) for im in (before, after)]
    if included is not None:
        ignored = ImageOps.invert(included).resize(thumbs[0].size, Image.Resampling.BOX)
        for image in thumbs:
            image.paste((127, 127, 127), (0, 0, *image.size), ignored)

    def density(channel, threshold):
        binary = channel.point(lambda value: 255 if value > threshold else 0)
        return binary.resize((6, 10), Image.Resampling.BOX).tobytes()

    edges = [density(im.convert("L").filter(ImageFilter.FIND_EDGES), 45) for im in thumbs]
    color = [density(im.convert("HSV").getchannel("S"), 65) for im in thumbs]
    delta = density(ImageChops.difference(*thumbs).convert("L"), 32)
    # At least a fifth of the cells must have edges on both sides, substantial
    # local change and a significant saturated area on at least one side.
    return sum(min(a, b) > 24 and change > 110 and max(c, d) > 60
               for a, b, change, c, d in zip(*edges, delta, *color)) >= 12


def inspect_pair(before, after, included, info, declared):
    """Flag mismatched setup and estimate shifts without changing scoring coordinates."""
    conditions = info.setdefault("review", [])
    for name in declared:
        conditions.append("Reported setup difference · " + name)
    if "media" not in declared and _media_difference(before, after, included):
        conditions.append("Widespread image changes. Verify the test photos and selected media.")
    left, right = _side_margin(before), _side_margin(after)
    if abs(left-right) > 3:
        conditions.append(f"Possible side borders ({left} vs {right} px per side). Verify viewport scaling.")
    a, b = before.convert("L"), after.convert("L")
    samples = [ImageStat.Stat(im, mask=included) for im in (a, b)]
    if min(s.stddev[0] for s in samples) > 12 and abs(samples[0].median[0]-samples[1].median[0]) > 155:
        conditions.append("Possible light/dark appearance mismatch. Check theme and background.")
    if included is not None:
        box = included.getbbox()
        a, b = a.crop(box), b.crop(box)
        mask = included.crop(box)
        if mask.getextrema()[0] == 0:
            # Exclude dynamic content from the alignment estimate as well.
            a.paste(127, mask=mask.point(lambda v: 255-v), box=(0, 0, *a.size))
            b.paste(127, mask=mask.point(lambda v: 255-v), box=(0, 0, *b.size))
    dx, dy = _projection_shift(a, b, False), _projection_shift(a, b, True)
    if dx or dy:
        info["estimatedOffset"] = {"dx": dx, "dy": dy}
        info["notes"].append(f"Estimated shared edge shift X {dx:+d}, Y {dy:+d} px. Score uses original positions.")


def describe(visual):
    area = visual.get("comparisonArea")
    if not area:
        return ""
    full = visual["fullFrame"]
    lines = [f"Full frame {full['changedPixelRatio']:.3%} ({full['changedPixels']:,} changed)",
             f"Scored area {visual['changedPixelRatio']:.3%}"]
    for item in area.get("insets", []):
        left, top, right, bottom = item["edges"]
        lines.append(f"{item['source']} · top {top}, bottom {bottom}, left {left}, right {right} px")
    if area.get("regions"):
        lines.append("Ignored areas (x, y, width, height) " + ", ".join(
            str(tuple(box[k] for k in ("x", "y", "width", "height"))) +
            (" normalized" if box.get("normalized") else "") for box in area["regions"]))
    if area.get("ocr"):
        lines.append("OCR · " + area["ocr"])
    return " | ".join([*lines, *area["notes"]])
