"""Local, width-relative design review. Findings never participate in pixel scoring."""

from dataclasses import dataclass
from itertools import groupby
from statistics import median

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

from osdiff.difference_types import _bands, geometry_text
from osdiff.fsutil import private_file


@dataclass
class Feature:
    label: str
    box: tuple  # native left, top, right, bottom
    color: tuple = ()
    parts: tuple = ()
    lines: int = 0


def _dominant(image):
    small = image.copy()
    small.thumbnail((80, 80), Image.Resampling.NEAREST)
    n, color = max(small.getcolors(6400))
    return color if n >= small.width * small.height * .43 else ()


def _ink(image, background, threshold):
    r, g, b = ImageChops.difference(image, Image.new("RGB", image.size, background)).split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > threshold else 0)


def _inside(box, mask):
    return mask is None or mask.crop(box).getextrema()[0] == 255


def _spans(mask, gap=0):
    spans = []
    for a, b in _bands(mask.getprojection()[0]):
        if spans and a-spans[-1][1] <= gap:
            spans[-1] = spans[-1][0], b
        else:
            spans.append((a, b))
    return spans


def _panels(im, mask):
    """Find large uniform surrounds with an inset rectangle, even at low contrast."""
    w, h = im.size
    pixels, right = im.load(), w-1
    sides = (pixels[0, y] if pixels[0, y] == pixels[right, y] else None for y in range(h))
    bottom = 0
    for color, group in groupby(sides):
        top = bottom
        bottom += sum(1 for _ in group)
        outer = (0, top, w, bottom)
        if not color or bottom-top == h or bottom-top < .18*w or not _inside(outer, mask):
            continue
        band = _ink(im.crop(outer), color, 3)
        # The middle of each edge avoids controls overlapping a corner.
        across = band.crop((0, band.height*2//5, w, band.height*3//5)).getbbox()
        down = band.crop((w*2//5, 0, w*3//5, band.height)).getbbox()
        if not across or not down:
            continue
        l, r = across[0], across[2]
        t, b = down[1], down[3]
        if min(l, w-r, t, band.height-b) < 2 or r-l < w*.32 or b-t < w*.15:
            continue
        inner = (l, t, r, b)
        if band.crop(inner).histogram()[255] < .88*(r-l)*(b-t):
            continue
        if band.histogram()[255] > (r-l)*(b-t)*1.12:
            continue
        yield Feature("Panel", outer, color)
        yield Feature("Inset area", (l, top+t, r, top+b), _dominant(im.crop((l,top+t,r,top+b))))


def _details(im, box, fill):
    """Separate contrasting glyphs and labels on a filled control."""
    x, y, r, b = box
    height = b-y
    pad = max(1, height//6)
    inner = im.crop((x+pad, y+pad, r-pad, b-pad))
    mask = _ink(inner, fill, 45)
    spans = _spans(mask, height//6)
    if len(spans) > 4:
        return
    for l, s in spans:
        sub = mask.crop((l, 0, s, mask.height)).getbbox()
        if not sub or sub[3]-sub[1] < height*.09:
            continue
        bounds = (x+pad+l, y+pad+sub[1], x+pad+s, y+pad+sub[3])
        role = "Control label" if abs((l+s)/2-inner.width/2) < inner.width*.18 else "Control icon"
        yield Feature(role, bounds)


def _features(im, included):
    w, h = im.size
    if min(w, h) < 12:
        return []
    background = _dominant(im)
    if not background:
        # Colorful content can outweigh the page background.
        background = _dominant(im.crop((0, 0, max(1, w//40), h)))
    if not background:
        return []
    result = list(_panels(im, included))
    if not result and included is None and all(low == high for low, high in im.getextrema()):
        return [Feature("Solid screen", (0, 0, w, h), background)]
    mask = _ink(im, background, 18)
    if included is not None:
        mask = ImageChops.multiply(mask, included)
    text = None
    for y, b in _bands(mask.getprojection()[1]):
        if len(result) >= 96:
            break
        strip = mask.crop((0, y, w, b))
        # Separate a thin active indicator from a full-width pale separator.
        if b-y <= max(8, w*.015):
            strong = _ink(im.crop((0, y, w, b)), background, 56)
            if included is not None:
                strong = ImageChops.multiply(strong, included.crop((0, y, w, b)))
            if strong.getbbox():
                strip = strong
        spans = _spans(strip)
        if len(spans) > 128:
            continue
        pieces = []
        for x, r in spans:
            sub = strip.crop((x, 0, r, b-y)).getbbox()
            if sub:
                pieces.append((x, y+sub[1], r, y+sub[3]))
        if not pieces:
            continue
        full = (pieces[0][0], y, pieces[-1][2], b)
        if len(pieces) >= 3 and b-y <= w*.22 and _inside(full, included):
            sizes = [r-x for x, _, r, _ in pieces]
            if len(pieces) <= 10 and median(sizes) >= .68*(b-y) and min(sizes) >= .6*median(sizes):
                role = "Tile row" if median(sizes) > .08*w else "Icon row"
                result.append(Feature(role, full, parts=tuple(pieces)))
                if role == "Tile row":
                    for box in pieces:
                        if box[2]-box[0] > 1.1*median(sizes):
                            result.append(Feature("Larger tile outline", box))
                continue
            if len(pieces) >= 5:
                if (text and 0 <= y-text.box[3] <= .6*(b-y) and abs(full[0]-text.box[0]) < .12*w
                        and _inside((0, text.box[1], w, b), included)):
                    text.box = (min(text.box[0], full[0]), text.box[1], max(text.box[2], full[2]), b)
                    text.lines += 1
                else:
                    text = Feature("Text-like row", full, lines=1)
                    result.append(text)
                continue
        for box in pieces:
            x, t, r, u = box
            width, height = r-x, u-t
            if width < 4 or not _inside(box, included):
                continue
            fill = _dominant(im.crop(box))
            if width >= .1*w and height <= max(6, w*.014):
                result.append(Feature("Indicator line", box, fill))
            elif min(width, height) >= max(5, w*.018):
                if width >= 2.4*height and fill and fill != background:
                    result.append(Feature("Wide control", box, fill))
                    result.extend(_details(im, box, fill))
                elif height >= .27*w and width > .16*w:
                    result.append(Feature("Image or content", box))
                    ink = _ink(im.crop(box), background, 64)
                    # Require a broad inset, excluding edge shadows and the bottom rim.
                    coverage = ink.resize((1, height), Image.Resampling.BOX)
                    inner = coverage.crop((0, 0, 1, int(height*.94))).point(
                        lambda v: 255 if v >= 110 else 0).getbbox()
                    if inner and inner[3]-inner[1] > height*.45 and inner[3] < height*.92:
                        # Sample the paper or border below an inset image, away from the shadow.
                        patch = im.crop((x+width//4, t+inner[3], r-width//4, u-max(1,height//24)))
                        color = tuple(round(v) for v in ImageStat.Stat(patch).mean)
                        result.append(Feature("Lower border", (x, t+inner[3], r, u), color))
                else:
                    core = _ink(im.crop(box), background, 54).getbbox()
                    if core and core[2]-core[0] >= width*.8 and core[3]-core[1] >= height*.8:
                        box = (x+core[0], t+core[1], x+core[2], t+core[3])
                    result.append(Feature("Small control", box, fill if fill != background else ()))
    return result[:96]


def _rect(box, scale=1):
    x, y, r, b = box
    return [round(n*scale) for n in (x, y, r-x, b-y)]


def _nearest(item, source, targets, dest):
    """Compare relative centers. Reject ambiguous repeated elements."""
    x, y, w, h = _rect(item.box)
    candidates = []
    for other in targets:
        if item.label != other.label:
            continue
        a, b, c, d = _rect(other.box)
        dx = abs((x+w/2)/source.width-(a+c/2)/dest.width)
        dy = abs((y+h/2)/source.height-(b+d/2)/dest.height)
        error = max(abs(w/source.width-c/dest.width)/max(w/source.width,c/dest.width),
                    abs(h/source.height-d/dest.height)/max(h/source.height,d/dest.height))
        if dx <= .15 and dy <= .16 and error < .72:
            candidates.append((dx+dy+.08*error, other))
    candidates.sort(key=lambda pair: pair[0])
    if candidates and (len(candidates) == 1 or candidates[1][0]-candidates[0][0] > .012):
        return candidates[0][1]


def _hex(rgb):
    return "#%02X%02X%02X" % rgb


def _finding(a, b, ref, app):
    factor = ref.width / app.width
    before = _rect(a.box)
    after = _rect(b.box, factor)
    x, y, w, h = before
    u, v, s, t = after
    changes = []
    data = dict(label=a.label, before=before, after=after, appNative=_rect(b.box),
                dx=u-x, dy=v-y, dw=s-w, dh=t-h)
    if (w, h) != (s, t):
        changes.append(f"{w} x {h} to {s} x {t} px")
    if x != u or y != v:
        changes.append(f"X {u-x:+d}, Y {v-y:+d} px")
    if a.label in {"Inset area", "Wide control"}:
        edge = (ref.width-a.box[2], round((app.width-b.box[2])*factor))
        if x != u or edge[0] != edge[1]:
            changes.append(f"Left/right gaps {x}/{edge[0]} to {u}/{edge[1]} px")
    if a.color and b.color and a.color != b.color:
        data.update(designColor=_hex(a.color), appColor=_hex(b.color))
        changes.insert(0, f"{_hex(a.color)} to {_hex(b.color)}")
    if a.label == "Inset area" and w != s:
        changes.append(f"Screen width {w/ref.width:.1%} to {(b.box[2]-b.box[0])/app.width:.1%}")
    if a.parts and b.parts:
        widths = [round(median(r-x for x, _, r, _ in item.parts)*scale)
                  for item, scale in ((a, 1), (b, factor))]
        if len(a.parts) != len(b.parts):
            changes.insert(0, f"{len(a.parts)} to {len(b.parts)} items")
        elif widths[0] != widths[1]:
            changes.insert(0, f"{len(a.parts)} items, width {widths[0]} to {widths[1]} px")
        if a.label == "Tile row" and len(a.parts) == len(b.parts):
            samples = []
            for i, boxes in enumerate(zip(a.parts, b.parts), 1):
                colors = []
                for im, (left, top, right, bottom) in zip((ref, app), boxes):
                    cx, cy = (left+right)//2, (top+bottom)//2
                    radius = min(8, (right-left)//4, (bottom-top)//4)
                    if radius < 2:
                        break
                    patch = im.crop((cx-radius, cy-radius, cx+radius, cy+radius))
                    if any(low != high for low, high in patch.getextrema()):
                        break
                    colors.append(_hex(patch.getpixel((0, 0))))
                if len(colors) == 2:
                    samples.append(dict(column=i, design=colors[0], app=colors[1]))
            if samples:
                data["solidSamples"] = samples
                edits = [v for v in samples if v["design"] != v["app"]]
                if edits:
                    first = edits[0]
                    changes.insert(0, f"Tile {first['column']}  {first['design']} to {first['app']}" +
                                   (f" and {len(edits)-1} more" if len(edits) > 1 else ""))
                    data["tileColorsChanged"] = True
    if a.lines != b.lines:
        changes.insert(0, f"Lines {a.lines} to {b.lines}")
    # Aligned appearance is descriptive only. Never use it for a full-screen verdict.
    patches = [im.crop(f.box).resize((64, 64), Image.Resampling.BOX) for im, f in ((ref, a), (app, b))]
    r, g, blue = ImageChops.difference(*patches).split()
    ratio = sum(ImageChops.lighter(ImageChops.lighter(r,g),blue).histogram()[19:])/4096
    if ratio > .025 and "designColor" not in data and (not changes or a.label in
            ("Control label", "Control icon", "Text-like row", "Image or content")):
        kind = {"Control icon": "Icon shape", "Control label": "Label appearance",
                "Text-like row": "Text layout", "Image or content": "Image / content"}.get(a.label, "Appearance")
        changes.append(f"{kind} differs")
    if changes:
        if data.get("solidSamples") and not data.get("tileColorsChanged"):
            changes.append(f"{len(data['solidSamples'])} solid centers match")
        category = ("Color" if "designColor" in data or data.get("tileColorsChanged") else
                    "Text" if a.label in ("Text-like row", "Control label") else
                    "Content" if ratio > .025 and a.label in {"Image or content", "Control icon"} else
                    "Appearance" if (x,y,w,h) == (u,v,s,t) else "Layout")
        return dict(data, category=category, details=changes, appearanceRatio=round(ratio, 4))


def analyze(ref, app, ref_mask=None, app_mask=None):
    """Keep both native coordinates and app measurements in Figma-width pixels."""
    original, observed = _features(ref, ref_mask), _features(app, app_mask)
    rows = []
    matched = 0
    for a in original:
        b = _nearest(a, ref, observed, app)
        if a.parts:
            # Repeated equally populated rows can be closer to the next row on
            # a taller screen. Preserve vertical order when both grids agree.
            left, right = ([i for i in group if i.label == a.label] for group in (original, observed))
            if len(left) == len(right) and [len(i.parts) for i in left] == [len(i.parts) for i in right]:
                b = right[left.index(a)]
                if abs(a.box[1]/ref.height - b.box[1]/app.height) > .16:
                    continue
            elif b is None or _nearest(b, app, original, ref) is not a:
                continue
        elif b is None or _nearest(b, app, original, ref) is not a:
            continue
        matched += 1
        finding = _finding(a, b, ref, app)
        if finding:
            rows.append(finding)
    rows.sort(key=lambda item: item["appNative"][1])
    for i, row in enumerate(rows, 1):
        row["number"] = i
    return dict(designSize=list(ref.size), appSize=list(app.size), scale=ref.width/app.width, findings=rows,
                matched=matched, unmatchedDesign=len(original)-matched, unmatchedApp=len(observed)-matched)


def add_pixel_fallback(review, regions):
    """Give unpaired changes a location without inventing a component match."""
    if review["findings"] or not regions or review["designSize"] != review["appSize"]:
        return
    review["pixelFallback"] = True
    for area in regions:
        box = _rect(area["bounds"])
        sample = area["sample"]
        details = [f"{area['changedPixels']:,} changed pixels", f"Region {box[2]} x {box[3]} px",
                   f"Sample at ({sample['x']}, {sample['y']})   {sample['before']} to {sample['after']}"]
        if area.get("estimatedGeometry") or area.get("edgeShift"):
            details.append(geometry_text(area))
        review["findings"].append(dict(number=area["number"], label=area["kind"], category="Pixels",
                                       before=box, after=box, appNative=box, details=details))


_COLORS = {"Pixels": "#97365e", "Appearance": "#873974", "Layout": "#ad3e08", "Text": "#2453a5", "Content": "#6e3799", "Color": "#ac1756"}
_INK, _BODY = "#14293f", "#39516c"
_MAX_MARKS = 16


def _text(draw, x, y, label, size=19, color=_INK, anchor="lm", width=0):
    font = ImageFont.load_default(size=size)
    while width and font.getlength(label) > width and size > 12:
        size -= 1
        font = ImageFont.load_default(size=size)
    draw.text((x, y), label, font=font, fill=color, anchor=anchor)


def _badge(draw, x, y, row):
    draw.ellipse((x-17, y-17, x+17, y+17), fill=_COLORS[row["category"]], outline="white", width=2)
    _text(draw, x, y, str(row["number"]), 18, "white", "mm")


def _picture(canvas, image, box, limit, zoom=None):
    x, y, w, h = limit
    patch = image.crop(box) if box else image
    scale = zoom or min(w/patch.width, h/patch.height)
    size = max(1, round(patch.width*scale)), max(1, round(patch.height*scale))
    left = x+(w-size[0])//2
    top = y+(h-size[1])//2 if box else y
    canvas.paste(patch.resize(size, Image.Resampling.LANCZOS), (left, top))
    return left, top, scale


def summary(review):
    if review.get("pixelFallback"):
        return ("No reliable component differences paired. Marks show changed pixel regions on the original grid. "
                "Inspect the close-ups for missing or added controls.")
    return (f"Estimated at {review['designSize'][0]} px wide. App minus design, measured from the top left. "
            f"{review['matched']} paired areas. Unpaired areas require inspection "
            f"({review['unmatchedDesign']} design, {review['unmatchedApp']} app).")


def _overview(ref, app, rows, page, pages, review):
    canvas = Image.new("RGB", (1820, 1130), "#f2f5f9")
    d = ImageDraw.Draw(canvas)
    _text(d, 38, 40, "UI REVIEW    /    FIGMA                                      COMPONENT COMPARISON", 18, "#006f58")
    _text(d, 38, 88, "Design and app at equal width", 36)
    _text(d, 1775, 49, f"Layout review    /    {page} of {pages}", 22, _BODY, "rm")
    width = max(1, min(375, int(858/max(ref.height/ref.width, app.height/app.width))))
    for i, (im, label) in enumerate(((ref, "Figma design"), (app, "App screenshot"), (app, "Detected differences"))):
        x = 32+i*402
        _text(d, x, 143, label, 22)
        if i < 2:
            _text(d, x+375, 143, f"{im.width} x {im.height}", 17, _BODY, "rm")
        left, top, scale = _picture(canvas, im, None, (x+(375-width)//2, 179, width, 858))
    # Only the third panel gets marks. Put badges beside their boxes, avoiding earlier badges.
    _text(d, 1285, 143, "Design to app    /    estimated px", 22)
    d.rounded_rectangle((1274, 177, 1788, 1038), radius=12, fill="white")
    if not rows:
        _text(d, 1292, 225, "No paired component differences detected.", 20)
        _text(d, 1292, 264, "Inspect unpaired content and the screen images.", 18, _BODY)
    pins = []
    for i, row in enumerate(rows):
        x, y, w, h = row["appNative"]
        x1, y1 = left+round(x*scale), top+round(y*scale)
        x2, y2 = left+round((x+w)*scale), top+round((y+h)*scale)
        color = _COLORS[row["category"]]
        d.rectangle((x1-3,y1-3,x2+3,y2+3), outline="white", width=1)
        d.rectangle((x1-2,y1-2,x2+2,y2+2), outline=color, width=2)
        anchor = min(1242, x2+19)
        desired = min(y1+14, (y1+y2)//2)
        available = (v for v in range(192, 1019, 2)
                     if all(abs(cx-anchor)>=36 or abs(py-v)>=36 for cx,py in pins))
        cy = min(available, key=lambda v: abs(v-desired), default=desired)
        target = max(y1, min(y2, cy))
        d.line([(x2, target), (anchor, cy)], fill=color, width=2)
        pins.append((anchor,cy))
        y = 205+i*53
        _badge(d, 1302, y, row)
        _text(d, 1330, y-10, row["label"]+"   /   "+row["category"], 18, color)
        _text(d, 1330, y+11, "   |   ".join(row["details"][:2]), 17, _BODY, width=441)
        if i+1 < len(rows):
            d.line((1291, y+27, 1772, y+27), fill="#dbe4ed")
    for row, pos in zip(rows, pins):
        _badge(d, *pos, row)
    _text(d, 38, 1080, summary(review), 19, _BODY, width=1745)
    return canvas


def _closeups(ref, app, rows):
    canvas = Image.new("RGB", (1590, 910), "#f2f5f9")
    d = ImageDraw.Draw(canvas)
    for x, label in [(30,"Area"), (118,"Figma design"), (483,"App screenshot"), (873,"Measurements at design width")]:
        _text(d, x, 40, label, 23)
    for i, row in enumerate(rows):
        top = 72+207*i
        d.rounded_rectangle((20, top, 1570, top+194), radius=10, fill="white")
        _badge(d, 60, top+97, row)
        crops = []
        for im, key in ((ref, "before"), (app, "appNative")):
            x, y, w, h = row[key]
            pad = max(4, round(min(w,h)*.12))
            crop = (max(0,x-pad), max(0,y-pad), min(im.width,x+w+pad), min(im.height,y+h+pad))
            crops.append((im, crop, ref.width/im.width))
        # The same magnification at design width preserves relative component sizes.
        zoom = min(min(347/(r-x), 176/(b-y))/factor for _, (x,y,r,b), factor in crops)
        for j, (im, crop, factor) in enumerate(crops):
            _picture(canvas, im, crop, (110+j*365, top+9, 347, 176), zoom*factor)
        _text(d, 873, top+31, row["label"]+"    /    "+row["category"], 23, _COLORS[row["category"]])
        for k, detail in enumerate(row["details"]):
            _text(d, 873, top+62+24*k, detail, 19, _BODY)
    return canvas


def render(ref, app, review, directory, prefix):
    """Produce portable pages shared by HTML, PDF and the raw result."""
    paths = []

    def save(image, name):
        path = directory / (prefix+"-"+name+".png")
        image.save(path)
        private_file(path)
        paths.append(path)

    findings = review["findings"]
    pages = max(1, (len(findings)+_MAX_MARKS-1)//_MAX_MARKS)
    for page in range(pages):
        start = page*_MAX_MARKS
        save(_overview(ref, app, findings[start:start+_MAX_MARKS], page+1, pages, review),
             f"layout-{page+1:02d}")
    for start in range(0, len(findings), 4):
        save(_closeups(ref, app, findings[start:start+4]), f"detail-{start//4+1:02d}")
    return paths
