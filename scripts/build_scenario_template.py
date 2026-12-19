"""Regenerate the blank Excel download using the scenario reader's own field lists."""

from pathlib import Path
import sys

from openpyxl import Workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.hyperlink import Hyperlink

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from osdiff.scenario_file import ACTIONS, FIGMA_PNG_HEADER, HEADERS, LOCATORS, PLATFORMS

OUTPUT = ROOT / "docs" / "templates" / "ui_review_scenario.xlsx"
NAVY, BLUE, TEAL = "142745", "2358BA", "086A60"
INK, PAPER, SKY, MINT = "233955", "FFFFFF", "EAF3FF", "E4F7F1"
COLUMNS = (*HEADERS, FIGMA_PNG_HEADER)
WIDTHS = (20, 24, 23, 41, 21, 21, 29)


def fill(color):
    return PatternFill("solid", fgColor=color)


def cell(ws, ref, value, bg=PAPER, color=INK, bold=False, size=11):
    c = ws[ref]
    c.value = value
    c.fill = fill(bg)
    c.font = Font(name="Calibri", size=size, color=color, bold=bold)
    c.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
    c.border = Border(bottom=Side(style="hair", color="BACCE3"))
    return c


def band(ws, row, text, bg=NAVY, size=12):
    ws.merge_cells(start_row=row, end_row=row, start_column=1, end_column=7)
    cell(ws, f"A{row}", text, bg, PAPER, True, size)
    ws.row_dimensions[row].height = 36 if size > 12 else 27


def setup(ws, title, color):
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 85
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0 if ws.title == "Scenario" else 1
    ws.sheet_properties.tabColor = color
    for index, width in enumerate(WIDTHS, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    band(ws, 1, title, size=16)


def headings(ws, row):
    ws.row_dimensions[row].height = 32
    for i, name in enumerate(COLUMNS, 1):
        cell(ws, f"{get_column_letter(i)}{row}", name, BLUE if i < 7 else TEAL, PAPER, True)


def link(ws, ref, target, label):
    c = cell(ws, ref, label, SKY, BLUE, True)
    c.hyperlink = Hyperlink(ref=ref, location=f"'{target}'!A1", display=label)


def prompt(ws, area, title, text, choices=None):
    if choices:
        rule = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', showDropDown=False)
        rule.showErrorMessage = True
        rule.errorTitle, rule.error = title, "Choose a value from the dropdown list."
    else:
        rule = DataValidation(type="none")
    rule.allowBlank = True
    rule.showInputMessage = True
    rule.promptTitle, rule.prompt = title, text
    ws.add_data_validation(rule)
    rule.add(area)


def entry_sheet(ws):
    setup(ws, "UI Review    /    Create a scenario", BLUE)
    ws.freeze_panes = "A7"
    ws.print_title_rows = "1:6"
    for row, label, tip in (
        (2, "Scenario name", "Enter a unique name, such as settings_check. Use letters, digits, dots, dashes or underscores. Start with a letter or digit."),
        (3, "Platform", "Choose android, ios or both from the dropdown. Use both only when the same steps and control identifiers work on both platforms."),
    ):
        cell(ws, f"A{row}", label, SKY, BLUE, True)
        cell(ws, f"B{row}", None, MINT, TEAL, True).number_format = "@"
        ws.merge_cells(f"C{row}:G{row}")
        cell(ws, f"C{row}", tip)
        ws.row_dimensions[row].height = 32
    ws.merge_cells("A4:B4")
    ws.merge_cells("C4:D4")
    ws.merge_cells("E4:G4")
    link(ws, "A4", "Guide", "Open the field guide")
    link(ws, "C4", "Examples", "See example rows")
    cell(ws, "E4", "Use the dropdowns in B3 and columns A and C. Fill green cells.", SKY, INK, True, 10)
    ws.row_dimensions[4].height = 28
    band(ws, 5, "Start in A7. Choose one action per row in run order. Include at least one checkpoint. Leave unused cells blank.", TEAL)
    headings(ws, 6)
    for row in range(7, 207):
        ws.row_dimensions[row].height = 28
        for col in "ABCDEFG":
            c = cell(ws, f"{col}{row}", None, SKY if col in "AC" else ("F6F9FC" if row % 2 == 0 else PAPER))
            if col != "F":
                c.number_format = "@"
    prompt(ws, "B3", "Platform", "Choose one platform or both for shared steps.", PLATFORMS)
    prompt(ws, "A7:A206", "Action", "Choose an action. Use checkpoint to capture a screen.", ACTIONS)
    prompt(ws, "C7:C206", "Locator type", "How should the tool find this control? Enter its matching value in D.", LOCATORS)
    prompt(ws, "B2", "Scenario name", "Try settings_check. Use a different name for each file in a run.")
    prompt(ws, "B7:B206", "Checkpoint ID", "Only for checkpoint. Use a unique screen ID such as home or settings.")
    prompt(ws, "D7:D206", "Locator value", "Copy the exact value from the app. Try com.example.app:id/settings_button.")
    prompt(ws, "E7:E206", "Text or seconds", "For type_text, enter test text. For sleep, enter seconds from 0 to 3600.")
    prompt(ws, "F7:F206", "Timeout", "Optional with C and D. Use a positive number of seconds up to 3600.")
    prompt(ws, "G7:G206", "Figma reference", "Only for checkpoint. Enter a PNG filename or local path, such as designs/home.png.")
    for area, formula in (
        ("B7:B206", '$A7="checkpoint"'),
        ("C7:D206", 'OR($A7="tap",$A7="wait_for",$A7="type_text",AND($A7="checkpoint",COUNTA($C7:$F7)>0))'),
        ("E7:E206", 'OR($A7="type_text",$A7="sleep")'),
    ):
        ws.conditional_formatting.add(area, FormulaRule(formula=[formula], fill=fill(MINT)))


def guide_sheet(ws):
    setup(ws, "UI Review    /    How to fill in your workbook", TEAL)
    ws.freeze_panes = "A2"
    rows = [
        "01    Set up your test",
        ("B2    Scenario name", "Save a copy as .xlsx. Enter a short name such as profile_check. Start with an English letter or digit. Avoid spaces and a trailing dot. Each scenario in a run needs a different name."),
        ("B3    Platform", "Choose android or ios. Choose both only when the app exposes identical controls on both platforms. Otherwise save a separate file for each platform."),
        ("Row 7 onward", "Enter one action per row on Scenario. The tool runs rows from top to bottom. Keep the sheet name and row 6 headings unchanged. Use plain values, leave unused cells empty and include a checkpoint."),
        "02    Choose an action in column A",
        ("checkpoint", "Capture the current screen. In B, give it a unique ID such as home. To check that a control is displayed before capture, also fill C and D. Use G only for a design comparison."),
        ("tap", "Fill C and D to identify a button or other control. A tap does not capture a screenshot. Add a checkpoint after the tap to compare the destination."),
        ("wait_for", "Fill C and D to wait until a control is present. Optionally enter a timeout in F. Use a checkpoint with a locator to check visibility before capture."),
        ("type_text", "Fill C and D for the text field. Enter test text in E. This clears the existing text first. Use test data and keep passwords and personal information out of the workbook."),
        ("back", "Leave B through G empty. Request the device or app Back action. If your app uses an on-screen back button, use tap with that button’s locator instead."),
        ("sleep", "Enter a fixed delay in E, in seconds from 0 to 3600. Leave the other fields empty. Prefer wait_for when an identifiable control signals the screen is ready."),
        "03    Find controls and attach design images",
        ("C and D    Locator", "Inspect the target control with Appium Inspector. For Android, choose id and copy its resource-id into D. For iOS, choose accessibility_id and copy its accessibility identifier. Verify it identifies just one control."),
        ("Other locator types", "xpath and class_name can work on either platform. android_uiautomator is Android only. ios_predicate and ios_class_chain are iOS only. Enter the matching selector in D."),
        ("F    Timeout", "Optional with a locator. Enter seconds greater than zero and at most 3600. Leaving F blank allows 10 seconds for tap, wait_for or type_text and 5 seconds for a checkpoint check."),
        ("G    Figma PNG", "For a design checkpoint, type home.png if it sits beside this workbook, or designs/home.png for a subfolder. Leave G empty for app-to-app checks. Put each filename on its checkpoint row only."),
        "04    Save and run",
        ("Dashboard → Inputs", "Save the file. Choose Use scenario files, or Run a JSON or Excel procedure for Figma. Click Browse files, select your copy and expand the step count to review the checkpoints and PNG matches."),
        ("Review before starting", "Correct errors and click Check again after saving changes. Review every action before running on a test device. Explicit steps can change app data. Reports can include a copy of this file."),
    ]
    for row, item in enumerate(rows, 2):
        if isinstance(item, str):
            band(ws, row, item, TEAL)
            continue
        label, text = item
        ws.merge_cells(f"A{row}:B{row}")
        ws.merge_cells(f"C{row}:G{row}")
        cell(ws, f"A{row}", label, SKY, BLUE, True)
        cell(ws, f"C{row}", text)
        ws.row_dimensions[row].height = 42


def examples_sheet(ws):
    setup(ws, "UI Review    /    Examples only    ·    No steps run from this tab", TEAL)
    band(ws, 2, "Enter the example values on Scenario starting at row 7. Replace sample control IDs with real ones. Paste values only.", TEAL, 11)
    examples = [
        ("01    First screen only    /    B2 = first_screen    /    B3 = both",
         [("checkpoint", "launch")]),
        ("02    Open Settings and compare with Figma    /    B2 = settings_check    /    B3 = android",
         [("checkpoint", "home", None, None, None, None, "home.png"),
          ("tap", None, "id", "com.example.app:id/settings_button", None, 10),
          ("wait_for", None, "id", "com.example.app:id/settings_title", None, 10),
          ("checkpoint", "settings", "id", "com.example.app:id/settings_title", None, 5, "settings.png")]),
        ("03    Enter a search term    /    B2 = search_check    /    B3 = ios",
         [("tap", None, "accessibility_id", "open_search"),
          ("type_text", None, "accessibility_id", "search_field", "sample", 10),
          ("sleep", None, None, None, 1),
          ("checkpoint", "search_results", "accessibility_id", "results_list", None, 5),
          ("back",)]),
    ]
    row = 4
    for title, steps in examples:
        band(ws, row, title)
        headings(ws, row + 1)
        row += 2
        for step in steps:
            for col in range(7):
                value = step[col] if col < len(step) else None
                cell(ws, f"{get_column_letter(col+1)}{row}", value, MINT if value is not None else "F6F9FC", INK)
            ws.row_dimensions[row].height = 32
            row += 1
        row += 1
    band(ws, row, "For example 02, store both PNGs beside the workbook. For app-to-app testing, leave column G empty.", TEAL, 11)


def main():
    book = Workbook()
    book.properties.creator = "UI Review"
    book.properties.title = "UI Review scenario template"
    book.active.title = "Scenario"
    entry_sheet(book.active)
    guide_sheet(book.create_sheet("Guide"))
    examples_sheet(book.create_sheet("Examples"))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    book.save(OUTPUT)


if __name__ == "__main__":
    main()
