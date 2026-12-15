"""Render a portable PDF from the same evidence and status as the HTML report."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from osdiff import DISPLAY_NAME
from osdiff.fsutil import private_file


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
    canvas.drawString(MARGIN, 17, f"{DISPLAY_NAME} test details")
    canvas.drawRightString(PAGE[0] - MARGIN, 17, f"Page {document.page}")


def design_capture_notes(design):
    if design.get("navigation") == "current":
        yield "Captured the operator-selected open screen."
    elif design.get("navigation") == "approved-screen":
        yield "Opened the target by replaying its approved screen route."
    for viewport in design.get("viewports", []):
        settings = viewport.get("applied") or viewport.get("requested", {})
        restored = "Original display settings verified after capture." if viewport.get("restored") else (
            "Display restoration could not be verified."
        )
        yield f"Android viewport {settings.get('size', 'unavailable')} at {settings.get('density', 'device')} dpi. {restored}"


def write_pdf_report(root, title, project_name, results, summary, *, run_details=None, provenance=None,
                     installed_apps=None, coverage=None):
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
    for system, reason in run_details.get("skippedPlatforms", {}).items():
        story.append(_paragraph(f"Skipped {system}. {reason}"))
    if installed_apps:
        story.append(_paragraph("Both installed apps ran sequentially on the same device and OS. Relaunch preserved app data."))
    if design := run_details.get("designReference"):
        story.append(_paragraph(f"Design revision {design['revision']} | Results cover the mapped visual checkpoints."))
        story.extend(_paragraph(note) for note in design_capture_notes(design))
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

    for row in results:
        for label, path in _comparison_images(root, row, design=bool(design)):
            picture = Image(str(path), lazy=2, hAlign="CENTER")
            factor = min(BODY_WIDTH / picture.imageWidth, 413 / picture.imageHeight)
            picture.drawWidth = picture.imageWidth * factor
            picture.drawHeight = picture.imageHeight * factor
            story.extend([
                PageBreak(), _paragraph(f"{row['platform']} / {row['scenario']} / {row['checkpoint']}"),
                _paragraph(f"{row['comparisonStatus']} | {label}", "heading"),
                _paragraph(", ".join(row.get("reasons", [])) or "No material regression"),
                Spacer(1, 8), picture,
            ])

    output = root / "test-details.pdf"
    with NamedTemporaryFile(dir=root, prefix=".test-details-", suffix=".pdf", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        document = SimpleDocTemplate(str(temporary), pagesize=PAGE, title=title,
                                     leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN, bottomMargin=MARGIN)
        document.build(story, onFirstPage=_footer, onLaterPages=_footer)
        temporary.replace(output)
        private_file(output)
    finally:
        temporary.unlink(missing_ok=True)
    return output
