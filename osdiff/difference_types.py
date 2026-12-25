"""Estimate Figma change types using local OCR and screenshot geometry."""

import csv
import re
import shutil
import subprocess
from io import BytesIO, StringIO
from pathlib import Path
from unicodedata import normalize

from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat


_LOCAL_MODELS = Path.home() / ".local/share/ui-review/tessdata"


def _ocr_options(languages):
    if languages == "auto":
        if all((_LOCAL_MODELS / f"{lang}.traineddata").is_file() for lang in ("eng", "jpn")):
            return "eng+jpn", ["--tessdata-dir", str(_LOCAL_MODELS)]
        return "eng", []
    return languages, []


def _read_text(executable, source, languages):
    """Return recognized lines and bounds without writing screenshots or text to disk."""
    image = source.copy()
    image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    scale_x, scale_y = source.width / image.width, source.height / image.height
    try:
        languages, options = _ocr_options(languages)
        result = subprocess.run([executable, "stdin", "stdout", *options, "-l", languages, "--psm", "11", "-c", "tessedit_create_tsv=1"],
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


def _appearance(before, after, bounds, offsets_out=None):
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
    offsets = range(-12, 13)
    scores = [(overlap(dx, dy), dx, dy) for dx in offsets for dy in offsets]
    best, x, y = max(scores)
    if best >= .72 and best - aligned >= .26:
        if offsets_out is not None and max(score for score, dx, dy in scores
                                           if max(abs(x-dx), abs(y-dy)) > 2) < best-.08:
            # The search shifts the app back onto the reference. Report the inverse.
            sx = (crop[2]-crop[0]) / patches[0].width
            sy = (crop[3]-crop[1]) / patches[0].height
            offsets_out.update(dx=round(-x*sx), dy=round(-y*sy), precision=round(max(sx, sy), 1))
        return "Position"
    return "Image / content"


def _text_checks(before, after, info):
    """Only report setup signals. Discard recognized strings after classification."""
    texts = [" ".join(line for line, _ in lines).lower() for lines in (before, after)]

    def script(text):
        if len(re.findall(r"[ぁ-ヿ一-鿿]", text)) >= 5:
            return "Japanese"
        if len(re.findall(r"[a-z]{3,}", text)) >= 5:
            return "Latin"

    scripts = [script(t) for t in texts]
    if all(scripts) and scripts[0] != scripts[1]:
        info["review"].append("Different writing systems detected. Verify app language.")
    connected = [bool(re.search(r"instax[- ]?[a-z0-9]{5,}|切断する|接続済み", t)) for t in texts]
    offline = [bool(re.search(r"connect printer|not connected|接続されていません", t)) for t in texts]
    if any(connected[i] and not offline[i] and offline[1-i] for i in (0, 1)):
        info["review"].append("Possible printer connection mismatch. Check both printer states.")


def classify(before, after, regions, languages="eng", *, shifts=None, info=None):
    """Describe likely visual changes without using the classifications for scoring."""
    ocr = shutil.which("tesseract") if isinstance(languages, str) and languages else None
    before_text, after_text = (_read_text(ocr, image, languages) if ocr else [] for image in (before, after))
    if info is not None:
        info["ocr"] = _ocr_options(languages)[0] if ocr else "Unavailable or disabled"
        if ocr and not (before_text or after_text):
            info["notes"].append("No reliable text detected. Verify labels visually.")
        _text_checks(before_text, after_text, info)
    annotations = []
    for index, bounds in enumerate(regions, 1):
        expected, actual = (_regional_text(lines, bounds) for lines in (before_text, after_text))
        offset = {}
        kind = _text_type(expected, actual) or _appearance(before, after, bounds, offset)
        if shifts is not None and offset:
            shifts[index] = offset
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


def _isolated_shape(before, after, bounds, included):
    """Compare foreground bounds only for similar silhouettes on a uniform shared background."""
    x, y, right, bottom = bounds
    if (right - x) * (bottom - y) > 1_000_000:
        return None
    for pad in (5, 16, 48, 120, 256):
        box = (max(0, x-pad), max(0, y-pad), min(before.width, right+pad), min(before.height, bottom+pad))
        if included is not None and included.crop(box).getextrema()[0] == 0:
            return None
        background = before.getpixel(box[:2])
        shapes = []
        for image in (before, after):
            patch = image.crop(box)
            channels = ImageChops.difference(patch, Image.new("RGB", patch.size, background)).split()
            mask = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2]).point(
                lambda value: 255 if value > 16 else 0)
            bbox = mask.getbbox()
            if not bbox:
                break
            l, t, r, b = bbox
            if min(l, t, mask.width-r, mask.height-b) < 2:
                break
            if min(r-l, b-t) < 3:
                return None
            shape = mask.crop(bbox)
            if shape.histogram()[255] < .25 * shape.width * shape.height:
                return None
            shapes.append(((box[0]+l, box[1]+t, r-l, b-t), shape))
        if len(shapes) != 2:
            continue
        (old, a), (new, b) = shapes
        if old == new:
            return None
        # Reject unrelated neighboring content, including a change outside the matched shapes.
        if (x < min(old[0], new[0])-3 or y < min(old[1], new[1])-3 or
                right > max(old[0]+old[2], new[0]+new[2])+3 or bottom > max(old[1]+old[3], new[1]+new[3])+3):
            return None
        resized = b.resize(a.size, Image.Resampling.NEAREST)
        union = ImageChops.lighter(a, resized).histogram()[255]
        overlap = ImageChops.darker(a, resized).histogram()[255]
        if not union or overlap / union < .96:
            return None
        return {"before": list(old), "after": list(new),
                "dx": new[0]-old[0], "dy": new[1]-old[1],
                "dw": new[2]-old[2], "dh": new[3]-old[3]}
    return None


def measure_region(before, after, included, group, number, kind):
    """Keep component counts separate even when bounding rectangles overlap."""
    count, bounds, sample = group
    x, y, right, bottom = bounds
    info = {"number": number, "kind": kind, "bounds": list(bounds), "changedPixels": count,
            "width": right-x, "height": bottom-y}
    if kind != "Text / string":
        geometry = _isolated_shape(before, after, bounds, included)
        if geometry:
            info["estimatedGeometry"] = geometry
    def color(image):
        return "#%02X%02X%02X" % image.getpixel(sample)
    info["sample"] = {"x": sample[0], "y": sample[1], "before": color(before), "after": color(after)}
    return info


def pixel_summary(visual):
    analysis = visual["pixelAnalysis"]
    w, h = visual["baselineSize"]
    return (f"{visual['changedPixels']:,} of {visual['includedPixels']:,} pixels changed "
            f"({visual['changedPixelRatio']:.3%}) | {visual['ignoredPixels']:,} ignored | "
            f"{w} x {h} px | RGB threshold > {analysis['threshold']} | Blur {analysis['blurRadius']:g} px")


def geometry_text(region):
    g = region.get("estimatedGeometry")
    if not g:
        if shift := region.get("edgeShift"):
            return f"X {shift['dx']:+d}, Y {shift['dy']:+d} px (edge match, {shift['precision']:g} px grid)"
        return "No reliable match"
    return f"X {g['dx']:+d}, Y {g['dy']:+d} px | W {g['dw']:+d}, H {g['dh']:+d} px"


def pixel_rows(analysis):
    for item in analysis["regions"]:
        x, y = item["bounds"][:2]
        sample = item["sample"]
        yield (f"{item['number']}. {item['kind']}", f"{item['changedPixels']:,}",
               f"({x}, {y}) / {item['width']} x {item['height']}",
               geometry_text(item),
               f"{sample['before']} to {sample['after']} at ({sample['x']}, {sample['y']})")


PIXEL_HEADERS = ("Likely change", "Screen px changed", "Origin / area size (px)", "Estimated shift / resize", "RGB sample")
PIXEL_NOTE = ("Coordinates start at the top left. Positive X moves right and positive Y moves down. "
              "W and H are changes in matched shape size. Changed areas can include multiple elements. "
              "Colors are single pixel samples before blur.")


def pixel_note(visual):
    analysis = visual["pixelAnalysis"]
    notes = [PIXEL_NOTE]
    if visual["dimensionChanged"]:
        notes.append("Candidate scaled to the baseline grid. Measurements use baseline pixels.")
    if analysis["otherChangedPixels"]:
        notes.append(f"{analysis['otherChangedPixels']:,} additional changed pixels outside the numbered groups.")
    return " ".join(notes)


def _bands(projection):
    start = None
    for i, value in enumerate([*projection, 0]):
        if value and start is None:
            start = i
        elif not value and start is not None:
            yield start, i
            start = None


def _components(image, included):
    """Find distinct foreground blocks separated by background gutters in a flat PNG."""
    sample = image.copy()
    sample.thumbnail((128, 128), Image.Resampling.NEAREST)
    frequency, background = max(sample.getcolors(128*128))
    if frequency < sample.width * sample.height * .25:
        return []
    channels = ImageChops.difference(image, Image.new("RGB", image.size, background)).split()
    mask = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2]).point(
        lambda v: 255 if v > 12 else 0)
    if included is not None:
        mask = ImageChops.multiply(mask, included)
    blocks = []
    for top, bottom in _bands(mask.getprojection()[1]):
        if bottom-top < 8:
            continue
        strip = mask.crop((0, top, mask.width, bottom))
        for left, right in _bands(strip.getprojection()[0]):
            if right-left < 8:
                continue
            for y1, y2 in _bands(strip.crop((left, 0, right, bottom-top)).getprojection()[1]):
                if y2-y1 < 8:
                    continue
                box = left, top+y1, right, top+y2
                w, h = right-left, y2-y1
                if w*h < max(144, image.width*image.height*.002) or w*h > image.width*image.height*.6:
                    continue
                if included is not None and included.crop(box).getextrema()[0] == 0:
                    continue
                shape = mask.crop(box)
                if shape.histogram()[255] < .60*w*h:
                    continue
                blocks.append((box, shape.resize((24, 24)), image.crop(box).resize((24, 24))))
                if len(blocks) >= 128:
                    return blocks
    return blocks


def component_analysis(before, after, included, threshold, blur):
    """Pair mutually closest unambiguous blocks, then score aligned appearance separately."""
    original, observed = (_components(image, included) for image in (before, after))
    forward = [[] for _ in original]
    reverse = [[] for _ in observed]
    for i, ((x, y, r, b), mask, patch) in enumerate(original):
        w, h = r-x, b-y
        for j, ((u, v, s, t), other, candidate) in enumerate(observed):
            dw, dh = abs(s-u-w)/w, abs(t-v-h)/h
            distance = ((u-x)**2 + (v-y)**2)**.5
            radius = max(32, .8*max(w, h))
            if max(dw, dh) > .5 or distance > radius:
                continue
            shape_error = ImageStat.Stat(ImageChops.difference(mask, other)).mean[0] / 255
            if shape_error > .16:
                continue
            color_error = ImageStat.Stat(ImageChops.difference(patch, candidate).convert("L")).mean[0] / 255
            cost = distance/radius + dw + dh + 2*shape_error + color_error
            forward[i].append((cost, j))
            reverse[j].append((cost, i))

    def best(options):
        ranked = sorted(options)
        if not ranked or ranked[0][0] > 1.25 or (len(ranked) > 1 and ranked[1][0]-ranked[0][0] < .15):
            return None
        return ranked[0][1]

    matches = []
    for i, (box, _, _) in enumerate(original):
        x, y, right, bottom = box
        w, h = right-x, bottom-y
        item = {"number": i+1, "before": [x, y, w, h]}
        matches.append(item)
        j = best(forward[i])
        if j is None or best(reverse[j]) != i:
            continue
        target = observed[j][0]
        u, v, r, b = target
        a, c = before.crop(box), after.crop(target)
        if c.size != a.size:
            c = c.resize(a.size, Image.Resampling.LANCZOS)
        if blur > 0:
            a, c = (p.filter(ImageFilter.GaussianBlur(blur)) for p in (a, c))
        red, green, blue = ImageChops.difference(a, c).split()
        delta = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        count = sum(delta.histogram()[threshold+1:])
        item.update(after=[u, v, r-u, b-v], dx=u-x, dy=v-y, dw=r-u-w, dh=b-v-h,
                    alignedChangedPixels=count, designPixels=w*h, alignedChangedRatio=count/(w*h))
    return matches


COMPONENT_HEADERS = ("Block", "Figma (x, y) / W x H", "App (x, y) / W x H", "Shift X, Y", "Resize W, H",
                     "Changed after alignment")
COMPONENT_NOTE = ("Estimated from visible PNG blocks, in pixels. App minus design. Positive X moves right, "
                  "positive Y moves down. App crops are aligned and scaled to design size before counting "
                  "appearance changes. Unmatched blocks need review. Screen scoring is unchanged.")


def component_rows(components):
    def rect(box):
        x, y, w, h = box
        return f"({x}, {y}) / {w} x {h}"
    for item in components:
        name = f"C{item['number']}"
        if "after" not in item:
            yield name, rect(item["before"]), "No reliable match", "-", "-", "-"
            continue
        yield (name, rect(item["before"]), rect(item["after"]), f"{item['dx']:+d}, {item['dy']:+d}",
               f"{item['dw']:+d}, {item['dh']:+d}",
               f"{item['alignedChangedPixels']:,} / {item['designPixels']:,} ({item['alignedChangedRatio']:.3%})")
