"""Render a portable PDF from the same evidence and status as the HTML report."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape
from zipfile import ZipFile

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfdoc, pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from osdiff import DISPLAY_NAME
from osdiff.fsutil import private_file
from osdiff import layout_review, viewport
from osdiff.difference_types import (COMPONENT_HEADERS, COMPONENT_NOTE, component_rows, PIXEL_HEADERS,
                                     pixel_note, pixel_rows, pixel_summary)


INK = colors.HexColor("#17314c")
MUTED = colors.HexColor("#455b71")
PALE = colors.HexColor("#eef3f8")
PAGE = landscape(A4)
MARGIN = 34
BODY_WIDTH = PAGE[0] - 2 * MARGIN - 12
STYLES = {
    "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=28, leading=32, textColor=INK),
    "heading": ParagraphStyle("heading", fontName="Helvetica-Bold", fontSize=15, leading=19, textColor=INK,
                              spaceBefore=13, spaceAfter=7),
    "body": ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=15, textColor=MUTED),
    "cell": ParagraphStyle("cell", fontName="Helvetica", fontSize=9, leading=12, textColor=INK),
    "header": ParagraphStyle("header", fontName="Helvetica-Bold", fontSize=9, leading=12, textColor=colors.white),
}


def _paragraph(value, style="body"):
    return Paragraph(escape(str(value)), STYLES[style])


def _table(headers, values, widths):
    cells = [[_paragraph(value, "header") for value in headers]]
    cells.extend([_paragraph(value, "cell") for value in row] for row in values)
    table = LongTable(cells, colWidths=[BODY_WIDTH * width for width in widths], repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), INK),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PALE]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return table


def _targets(run_details, provenance, installed_apps):
    if provenance:
        return [
            {"role": role, **provenance[role]}
            for role in ("baseline", "candidate") if provenance.get(role)
        ]
    if installed_apps:
        return [
            {
                "role": role,
                "platform": installed_apps.get("platform"),
                "osVersion": installed_apps.get("osVersion"),
                **installed_apps.get("deviceDetails", {}),
                **installed_apps.get("appDetails", {}).get(role, {}),
                "appId": installed_apps.get(f"{role}AppId"),
            }
            for role in ("baseline", "candidate")
        ]
    return run_details.get("targets", [])


def _target_row(target):
    identity = " / ".join(str(target[key]) for key in ("appId", "appArtifact") if target.get(key))
    release = target.get("osVersion")
    runtime = str(release) if release else "Unavailable"
    if target.get("apiLevel"):
        runtime = f"{release} / API {target['apiLevel']}" if release else f"API {target['apiLevel']}"
    os_parts = [runtime]
    for key, label in (("securityPatch", "patch"), ("buildFingerprint", "OS build")):
        if target.get(key):
            os_parts.append(f"{label} {target[key]}")
    sdk = "  ".join(
        f"{label} {target[key]}" for key, label in (
            ("compileSdk", "Compile"), ("targetSdk", "Target"), ("minimumSdk", "Minimum"),
        ) if target.get(key)
    )
    return (
        f"{target.get('platform', 'Unknown')} / {target['role'].title()}",
        target.get("model") or "Unavailable",
        " / ".join(os_parts),
        identity or "Unavailable",
        f"{target.get('appVersion') or 'Unavailable'} / {target.get('appBuild') or 'Unavailable'}",
        sdk or "Unavailable",
    )


def _comparison_images(root, result, *, design=False):
    images = result.get("images") or {}
    reference = "Figma frame" if design else "Baseline screenshot"
    actual = "App screenshot" if design else "Candidate screenshot"
    roles = (
        (("comparison", "Screen comparison"),) if images.get("comparison") else
        (("baseline", reference), ("candidate", actual), ("diff", "Difference image"))
    )
    for role, title in roles:
        reference = images.get(role)
        if reference:
            path = (root / reference).resolve()
            if path.is_relative_to(root) and path.is_file():
                yield title, path


def _footer(canvas, document):
    canvas.setStrokeColor(PALE)
    canvas.line(MARGIN, 29, PAGE[0] - MARGIN, 29)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 9)
    # Draw the UI Review mark in the footer, outside the comparison images.
    canvas.saveState()
    canvas.translate(MARGIN, 13)
    canvas.scale(.35, .35)
    canvas.setFillColor(colors.HexColor("#3269e5"))
    canvas.roundRect(0, 0, 40, 40, 11, fill=1, stroke=0)
    canvas.setStrokeColor(colors.white)
    canvas.setLineWidth(2.7)
    canvas.roundRect(8, 11, 15, 21, 3)
    canvas.roundRect(17, 7, 15, 21, 3, fill=1)
    canvas.lines([(21, 18, 24, 15), (24, 15, 29, 21)])
    canvas.restoreState()
    canvas.drawString(MARGIN + 19, 17, f"{DISPLAY_NAME} test details")
    canvas.drawRightString(PAGE[0] - MARGIN, 17, f"Page {document.page}")


def design_capture_notes(design):
    if design.get("navigation") == "current":
        yield "Captured the operator-selected open screen."
    elif design.get("navigation") == "manual":
        yield "Compared the named screens captured manually at the prepared device sizes."
        if scope := design.get("scope"):
            yield (f"Loaded {scope['loaded']} designs. Selected {scope['selected']} screens from "
                   f"{scope['captured']} available captures. Excluded {scope['excluded']} captures. "
                   f"Compared {scope.get('compared', 0)} with {scope.get('invalid', 0)} invalid.")
            yield "Capture times · " + ", ".join(design.get("captureTimes", []))
    elif design.get("navigation") == "approved-screen":
        yield "Opened the target by replaying its approved screen route."
    if design.get("folderBatch"):
        yield "Design scope includes all PNG exports directly in the selected folder."
    for viewport in design.get("viewports", []):
        settings = viewport.get("applied") or viewport.get("requested", {})
        restored = "Original display settings verified after capture." if viewport.get("restored") else (
            "Display restoration could not be verified."
        )
        yield f"Android viewport {settings.get('size', 'unavailable')} at {settings.get('density', 'device')} dpi. {restored}"


INPUT_ATTACHMENT = "test-inputs.zip"


def _file_spec(document, filename, data):
    stream = pdfdoc.PDFStream(pdfdoc.PDFDictionary({
        "Type": pdfdoc.PDFName("EmbeddedFile"),
        "Params": pdfdoc.PDFDictionary({"Size": len(data)}),
    }), data)
    contents = document.Reference(stream)
    name = pdfdoc.PDFString(filename)
    return document.Reference(pdfdoc.PDFDictionary({
        "Type": pdfdoc.PDFName("Filespec"), "F": name, "UF": name,
        "EF": pdfdoc.PDFDictionary({"F": contents, "UF": contents}),
    }))


def _embed_inputs(canvas, bundle):
    """Register the originals and archive for the visible PDF file links."""
    document = canvas._doc
    references = {INPUT_ATTACHMENT: _file_spec(document, INPUT_ATTACHMENT, bundle.path.read_bytes())}
    with ZipFile(bundle.path) as archive:
        for item in bundle.files:
            path = item["path"]
            references[path] = _file_spec(document, PurePosixPath(path).name, archive.read(path))
    names = []
    for path in sorted(references, key=lambda value: value.removeprefix("files/").encode("utf-16-be")):
        label = pdfdoc.PDFString(path.removeprefix("files/"), enc="utf-16-be")
        names.extend([label, references[path]])
    document.Catalog.Names = pdfdoc.PDFDictionary({
        "EmbeddedFiles": pdfdoc.PDFDictionary({"Names": pdfdoc.PDFArray(names)}),
    })
    canvas.beginForm("InputFileLinkAppearance", 0, 0, 1, 1)
    canvas.endForm()
    return references


def _input_font(label):
    if label.isascii():
        return "Helvetica"
    local = Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf")
    name = "UIReviewInputFiles" if local.is_file() else "HeiseiKakuGo-W5"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(local)) if local.is_file() else UnicodeCIDFont(name))
    return name


class _InputFileLink(Paragraph):
    def __init__(self, label, path, references):
        self.label = label
        self.path = path
        self.references = references
        style = ParagraphStyle("inputFileLink", parent=STYLES["body"], spaceAfter=5,
                               textColor=colors.HexColor("#14589e"), fontName=_input_font(label))
        super().__init__(f"<u>{escape(label)}</u>", style)

    def split(self, available_width, available_height):
        # Keep wrapped filenames and their attachment rectangle on one page.
        return []

    def draw(self):
        super().draw()
        canvas = self.canv
        corner = canvas.absolutePosition(0, 0)
        opposite = canvas.absolutePosition(self.width, self.height)
        appearance = canvas._doc.getXObjectName("InputFileLinkAppearance")
        canvas._addAnnotation(pdfdoc.PDFDictionary({
            "Type": pdfdoc.PDFName("Annot"), "Subtype": pdfdoc.PDFName("FileAttachment"),
            "Rect": pdfdoc.PDFArray([*corner, *opposite]), "Name": pdfdoc.PDFName("Paperclip"),
            "Contents": pdfdoc.PDFString(self.label), "FS": self.references[self.path],
            "AP": pdfdoc.PDFDictionary({"N": pdfdoc.PDFObjectReference(appearance)}),
        }))


def write_pdf_report(root, title, project_name, results, summary, *, run_details=None, provenance=None,
                     installed_apps=None, coverage=None, input_bundle=None):
    """Write the run summary and embed one combined image per available checkpoint."""
    root = root.resolve()
    run_details = run_details or {}
    run_status = summary["overallStatus"]
    stats = f"{run_status} | Valid checkpoints: {summary['checkpoints']} | High/Critical: {summary['highRisk']}"
    stats += f" | Review: {summary['review']} | Invalid: {summary['invalid']}"
    mode = run_details.get("mode") or (
        "compare-installed" if installed_apps else "market-run" if provenance else "auto-run" if coverage else "run"
    )
    story = [
        _paragraph(title, "title"),
        _paragraph(f"{project_name} | {mode} | {datetime.now().astimezone():%Y-%m-%d %H:%M %Z}"),
        Spacer(1, 9), _paragraph(stats, "heading"),
    ]
    input_references = {}
    for system, reason in run_details.get("skippedPlatforms", {}).items():
        story.append(_paragraph(f"Skipped {system}. {reason}"))
    if installed_apps:
        story.append(_paragraph("Both installed apps ran sequentially on the same device and OS. Relaunch preserved app data."))
    if design := run_details.get("designReference"):
        story.append(_paragraph(f"Design revision {design['revision']} | Results cover the mapped visual checkpoints."))
        story.extend(_paragraph(note) for note in design_capture_notes(design))
    if input_bundle:
        if input_bundle.files:
            story.append(Paragraph(f"<link href='#input-files' color='#14589e'><u>Input files ({len(input_bundle.files)})"
                                   f"</u></link> · Open the list of original files.", STYLES["body"]))
        if input_bundle.omitted:
            story.append(_paragraph(f"Input files omitted | {input_bundle.omitted} unavailable, unsupported, or sensitive."))
    if targets := _targets(run_details, provenance, installed_apps):
        story.extend([
            _paragraph("Apps and target OS", "heading"),
            _table(("Target", "Device model", "OS and build", "App ID or artifact", "Version / build", "SDK"),
                   [_target_row(target) for target in targets], (.11, .12, .18, .25, .16, .18)),
        ])
    if coverage:
        story.extend([
            _paragraph("Automatic discovery coverage", "heading"),
            _table(
                ("Platform", "Coverage", "Baseline screens", "Candidate captures", "Failed paths", "Reset"),
                [(platform, facts.get("coverageStatus", "Unknown"), facts.get("discoveredBaselineScreens", 0),
                  facts.get("candidateScreensReproduced", 0), facts.get("candidatePathFailures", 0),
                  facts.get("resetIsolationStatus", "Unknown")) for platform, facts in coverage.items()],
                (.12, .21, .17, .17, .13, .20),
            ),
        ])
        for facts in coverage.values():
            if facts.get("mode") == "reviewed_screen_map":
                story.append(_paragraph(facts["coverageNote"]))
    story.append(_paragraph("Checkpoint and execution results", "heading"))
    if results:
        story.append(_table(
            ("Platform", "Scenario", "Checkpoint", "Status", "Pixels changed", "Findings"),
            [(row["platform"], row["scenario"], row["checkpoint"], row["comparisonStatus"],
              f"{ratio:.2%}" if (ratio := row.get("visual", {}).get("changedPixelRatio")) is not None else "Unavailable",
              ", ".join(row.get("reasons", [])) or "No material regression") for row in results],
            (.09, .17, .16, .10, .13, .35),
        ))
    else:
        story.append(_paragraph("No checkpoint results were recorded."))

    if input_bundle and input_bundle.files:
        story.extend([PageBreak(), Paragraph("<a name='input-files'/>Input files", STYLES["heading"]),
                      _paragraph("Select a filename to open the copy supplied for this test."), Spacer(1, 8)])
        story.extend(_InputFileLink(item["path"].removeprefix("files/"), item["path"], input_references)
                     for item in input_bundle.files)
        story.append(Spacer(1, 9))
        story.append(_InputFileLink(f"Download all inputs ({INPUT_ATTACHMENT})", INPUT_ATTACHMENT, input_references))

    for row in results:
        layout = row.get("visual", {}).get("layoutReview")
        if layout:
            for page in layout["pages"]:
                path = (root / page).resolve()
                if not path.is_relative_to(root) or not path.is_file():
                    continue
                heading = "Layout review" if "-layout-" in path.name else "Component close-ups"
                picture = Image(str(path), lazy=2, hAlign="CENTER")
                scale = min(BODY_WIDTH / picture.imageWidth, 425 / picture.imageHeight)
                picture.drawWidth, picture.drawHeight = picture.imageWidth*scale, picture.imageHeight*scale
                story.extend([PageBreak(), _paragraph(f"{heading}  /  {row['scenario']}  /  {row['checkpoint']}  /  "
                                                      f"{row['comparisonStatus']}", "heading"),
                              _paragraph(layout_review.summary(layout)), Spacer(1, 6), picture])
            if not row["images"].get("comparison"):
                continue
        for label, path in _comparison_images(root, row, design=bool(design)):
            picture = Image(str(path), lazy=2, hAlign="CENTER")
            factor = min(BODY_WIDTH / picture.imageWidth, 413 / picture.imageHeight)
            picture.drawWidth = picture.imageWidth * factor
            picture.drawHeight = picture.imageHeight * factor
            story.extend([
                PageBreak(), _paragraph(f"{row['platform']} / {row['scenario']} / {row['checkpoint']}"),
                _paragraph(f"{row['comparisonStatus']} | {label}", "heading"),
                _paragraph(", ".join(row.get("reasons", [])) or "No material regression"),
            ])
            visual = row.get("visual", {})
            if visual.get("pixelAnalysis"):
                story.append(_paragraph(pixel_summary(visual)))
                if area_text := viewport.describe(visual):
                    story.append(_paragraph(area_text))
            elif annotations := visual.get("differenceRegions"):
                kinds = ", ".join(f"{item['number']}. {item['kind']}" for item in annotations)
                story.append(_paragraph(f"Likely change types | {kinds}"))
            story.extend([Spacer(1, 8), picture])
        visual = row.get("visual", {})
        if blocks := visual.get("designComponents"):
            story.extend([
                PageBreak(), _paragraph(f"{row['platform']} / {row['scenario']} / {row['checkpoint']}"),
                _paragraph("Design component comparison", "heading"), _paragraph(COMPONENT_NOTE), Spacer(1, 10),
                _table(COMPONENT_HEADERS, component_rows(blocks), (.07, .19, .19, .13, .13, .29)),
            ])
        if (analysis := visual.get("pixelAnalysis")) and analysis["regions"]:
            story.extend([
                PageBreak(), _paragraph(f"{row['platform']} / {row['scenario']} / {row['checkpoint']}"),
                _paragraph("Pixel analysis", "heading"), _paragraph(pixel_summary(visual)), Spacer(1, 10),
                _table(PIXEL_HEADERS, pixel_rows(analysis), (.17, .11, .19, .26, .27)),
                Spacer(1, 10), _paragraph(pixel_note(visual)),
            ])

    output = root / "test-details.pdf"

    def first_page(canvas, document):
        _footer(canvas, document)
        if input_bundle and input_bundle.files:
            input_references.update(_embed_inputs(canvas, input_bundle))

    with NamedTemporaryFile(dir=root, prefix=".test-details-", suffix=".pdf", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        document = SimpleDocTemplate(str(temporary), pagesize=PAGE, title=title,
                                     leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN)
        document.build(story, onFirstPage=first_page, onLaterPages=_footer)
        temporary.replace(output)
        private_file(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output
