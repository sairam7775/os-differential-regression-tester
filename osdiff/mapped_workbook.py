"""Export reviewed navigation with editable, read-only checkpoint assertions."""

import json
from io import BytesIO

from osdiff.scenario_file import LOCATORS, _seconds

DATA_SHEET = "_Reviewed map"
CHECK_SHEET = "Extra checks"
CHECK_HEADERS = ("Checkpoint ID", "Assertion", "Locator type", "Locator value",
                 "Expected text", "Timeout (seconds)", "Notes")
ASSERTIONS = ("displayed", "element_present", "enabled", "text_equals")


class MappedWorkbookScenario(dict):
    """Carry workbook assertions without changing the approved scenario content."""

    def __init__(self, document, workbook_assertions):
        super().__init__(document)
        self.workbook_assertions = workbook_assertions


def export_workbook(scenario):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    workbook = Workbook()
    overview = workbook.active
    overview.title = "Read me"
    status = scenario.get("review", {}).get("status", "draft")
    for row in (
        ("Baseline screen map", scenario["name"]),
        ("Review status", status),
        ("Coverage", scenario["screenMap"]["coverageStatus"]),
        ("Mapped steps", "Every captured screen and recorded successful route is listed in replay order."),
        ("Add checks", "Copy a checkpoint ID from Mapped steps into Extra checks. Fill in the assertion and locator columns."),
        ("Use as input", "An approved workbook runs the mapped routes and your extra assertions. Approve draft maps in the dashboard and download the approved workbook."),
        ("Combine files", "Choose this workbook and any other JSON or Excel scenarios together under Use scenario files."),
    ):
        overview.append(row)

    route = workbook.create_sheet("Mapped steps")
    route.append(("Step", "Action", "Checkpoint ID", "Screen", "Control / route"))
    screens = {item["id"]: item for item in scenario["screenMap"]["screens"]}
    for number, step in enumerate(scenario["steps"], 1):
        screen = screens.get(step.get("mappedScreen") or step.get("screen"), {})
        route.append((number, step["type"], step.get("id"), screen.get("title"), step.get("label")))
    if scenario["screenMap"].get("replayVerified") is False:
        overview["B4"] = "Observed in the open app. This workbook is for review."
        overview["B6"] = "Use regular mapping to verify routes from launch before creating a runnable workbook."
        for number, screen in enumerate(screens.values(), 1):
            action = "Opened manually" if screen.get("assisted") else "Observed only"
            route.append((number, action, screen["id"], screen.get("title"),
                          " → ".join(ref["label"] for ref in screen["path"])))

    checks = workbook.create_sheet(CHECK_SHEET)
    checks.append(CHECK_HEADERS)
    for column, choices in (("B", ASSERTIONS), ("C", LOCATORS)):
        picker = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=True,
                                showErrorMessage=True, error="Choose a listed value.")
        checks.add_data_validation(picker)
        picker.add(f"{column}2:{column}501")
    # Keep locator values and expected text literal, including leading zeros.
    for row in range(2, 502):
        for column in (1, 4, 5):
            checks.cell(row, column).number_format = "@"

    data = workbook.create_sheet(DATA_SHEET)
    data.sheet_state = "veryHidden"
    encoded = json.dumps(scenario, ensure_ascii=True, separators=(",", ":"))
    for offset in range(0, len(encoded), 30000):
        data.append((encoded[offset:offset + 30000],))
    ids = [step["id"] for step in scenario["steps"] if step["type"] == "checkpoint"]
    if ids:
        for row, checkpoint in enumerate(ids, 1):
            data.cell(row, 2, checkpoint).data_type = "s"
        workbook.defined_names.add(DefinedName("MappedCheckpoints", attr_text=f"'{DATA_SHEET}'!$B$1:$B${len(ids)}"))
        picker = DataValidation(type="list", formula1="=MappedCheckpoints", allow_blank=True,
                                showErrorMessage=True, error="Choose a mapped checkpoint.")
        checks.add_data_validation(picker)
        picker.add("A2:A501")

    sheets = [(overview, (25, 100)), (route, (10, 26, 42, 44, 54)),
              (checks, (37, 21, 25, 51, 24, 22, 40))]
    if transitions := scenario["screenMap"].get("transitions"):
        history = workbook.create_sheet("Navigation history", 2)
        history.append(("Step", "From", "Control", "To", "Destination screen"))
        for number, move in enumerate(transitions, 1):
            target = screens[move["to"]]
            history.append((number, move["from"], move["label"], move["to"], target["title"]))
        sheets.append((history, (10, 22, 44, 22, 52)))

    for sheet, widths in sheets:
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        for column, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(column)].width = width
        for cell in sheet[1]:
            cell.fill = PatternFill("solid", fgColor="17315B")
            cell.font = Font(color="FFFFFF", bold=True)
        if sheet is overview:
            for row in range(2, 8):
                sheet.row_dimensions[row].height = 31
                sheet.cell(row, 2).alignment = Alignment(wrap_text=True, vertical="center")
        # Strings discovered from an app must never become Excel formulas.
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def load_mapped_workbook(workbook):
    from osdiff.screen_map import validate_review

    try:
        values = workbook[DATA_SHEET].iter_rows(max_col=1, values_only=True)
        document = json.loads("".join(row[0] for row in values if row[0] is not None))
        if not isinstance(document, dict) or "screenMap" not in document:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise ValueError("The workbook's map data is invalid. Download the screen map again.") from exc
    validate_review(document)

    if CHECK_SHEET not in workbook:
        raise ValueError("Keep the Extra checks sheet in the workbook.")
    rows = workbook[CHECK_SHEET].iter_rows(max_col=len(CHECK_HEADERS))
    if tuple(cell.value for cell in next(rows, ())) != CHECK_HEADERS:
        raise ValueError("Keep the Extra checks column headings in row 1.")
    valid_ids = {step["id"] for step in document["steps"] if step["type"] == "checkpoint"}
    checks = {}
    for line, row in enumerate(rows, 2):
        cells = row[:6]
        if all(cell.value is None for cell in cells):
            continue
        try:
            if any(cell.data_type in {"f", "e"} for cell in cells):
                raise ValueError("Use plain values for assertions.")
            name, kind, strategy, value, expected, timeout = [
                "" if cell.value is None else str(cell.value) for cell in cells
            ]
            name, kind, strategy, value = (item.strip() for item in (name, kind, strategy, value))
            if name not in valid_ids:
                raise ValueError("Copy an existing checkpoint ID from Mapped steps.")
            if kind not in ASSERTIONS or strategy not in LOCATORS or not value:
                raise ValueError("Choose an assertion and locator type and enter a locator value.")
            if kind != "text_equals" and expected:
                raise ValueError("Expected text is only used for text_equals.")
            assertion = {"type": kind, "locator": {"strategy": strategy, "value": value}}
            if kind == "text_equals":
                assertion["value"] = expected
            if timeout:
                assertion["timeout"] = _seconds(timeout, "Timeout")
            checks.setdefault(name, []).append(assertion)
        except ValueError as exc:
            raise ValueError(f"Extra checks row {line}: {exc}") from exc
    return MappedWorkbookScenario(document, checks)
