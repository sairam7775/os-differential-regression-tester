"""Read explicit JSON scenarios or the scenario workbook template."""

import json
import math
import os
import re
from pathlib import Path
from zipfile import BadZipFile

from osdiff.system_ui import validate_scenario

SCENARIO_EXTENSIONS = {".json", ".xlsx"}
ACTIONS = ("checkpoint", "tap", "wait_for", "type_text", "back", "sleep")
LOCATORS = ("id", "accessibility_id", "xpath", "class_name", "android_uiautomator", "ios_predicate", "ios_class_chain")
PLATFORMS = ("android", "ios", "both")
HEADERS = ("Action", "Checkpoint ID", "Locator type", "Locator ID or value", "Text or seconds", "Timeout (seconds)")
FIGMA_PNG_HEADER = "Figma PNG"
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def _identifier(value, label):
    if (not isinstance(value, str) or not _IDENTIFIER.fullmatch(value)
            or value.endswith(".") or value.casefold() == "run-summary.json"):
        raise ValueError(f"{label} needs a simple ID using letters, numbers, dots, underscores, or dashes.")
    return value


def _seconds(value, label, *, allow_zero=False):
    try:
        result = float(value)
    except ValueError as exc:
        raise ValueError(f"{label} must be a number of seconds.") from exc
    if not math.isfinite(result) or result < 0 or (not allow_zero and result == 0):
        raise ValueError(f"{label} must be {'zero or greater' if allow_zero else 'greater than zero'}.")
    return result


def _step(values):
    action, checkpoint, strategy, target, argument, timeout = values
    if action not in ACTIONS:
        raise ValueError("Choose an action from the Action dropdown.")
    step = {"type": action}
    if action != "checkpoint" and checkpoint:
        raise ValueError("Checkpoint ID is only used for the checkpoint action.")
    if action not in {"type_text", "sleep"} and argument:
        raise ValueError("Text or seconds is only used for type_text and sleep.")
    if action == "checkpoint":
        step["id"] = _identifier(checkpoint, "Checkpoint ID")
    if action in {"tap", "wait_for", "type_text"} or strategy or target:
        if action in {"back", "sleep"} or strategy not in LOCATORS or not target:
            raise ValueError("Use a locator type and value together on a tap, wait_for, type_text, or checkpoint row.")
        locator = {"strategy": strategy, "value": target}
        evidence = step
        if action == "checkpoint":
            evidence = {"type": "displayed"}
            step["assertions"] = [evidence]
        evidence["locator"] = locator
        if timeout:
            evidence["timeout"] = _seconds(timeout, "Timeout")
    elif timeout:
        raise ValueError("Timeout requires a locator on this row.")
    if action == "type_text":
        if not argument:
            raise ValueError("Enter the text to type.")
        step["text"] = argument
    if action == "sleep":
        step["seconds"] = _seconds(argument, "Sleep duration", allow_zero=True)
    return step


def _load_excel(path):
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ModuleNotFoundError as exc:
        raise ValueError("Excel scenarios require openpyxl. Install the project requirements in .venv.") from exc

    try:
        workbook = load_workbook(path, read_only=True, keep_links=False)
    except (BadZipFile, InvalidFileException, KeyError, ValueError) as exc:
        raise ValueError(f"{path.name} could not be opened as an Excel workbook.") from exc

    try:
        from osdiff.mapped_workbook import DATA_SHEET, load_mapped_workbook

        if DATA_SHEET in workbook:
            return load_mapped_workbook(workbook)
        if "Scenario" not in workbook:
            raise ValueError("Use the template's Scenario sheet.")
        sheet = workbook["Scenario"]
        header = next(sheet.iter_rows(min_row=6, max_row=6, max_col=len(HEADERS) + 1), ())
        if tuple(cell.value for cell in header[:len(HEADERS)]) != HEADERS:
            raise ValueError("Keep the template's column headings in row 6.")
        has_figma_column = header[-1].value == FIGMA_PNG_HEADER
        column_count = len(HEADERS) + int(has_figma_column)
        for cell in (sheet["B2"], sheet["B3"]):
            if cell.data_type == "f":
                raise ValueError("Enter plain values in cells B2 and B3.")
        name = _identifier(str(sheet["B2"].value or "").strip(), "Scenario name in B2")
        platform = str(sheet["B3"].value or "").strip()
        if platform not in PLATFORMS:
            raise ValueError("Choose android, ios, or both in B3.")
        steps = []
        checkpoints = set()
        references = {}
        for number, cells in enumerate(sheet.iter_rows(min_row=7, max_col=column_count), 7):
            if all(cell.value is None for cell in cells):
                continue
            try:
                if any(cell.data_type in {"f", "e"} for cell in cells):
                    raise ValueError("Use plain values in scenario rows.")
                step = _step(["" if cell.value is None else str(cell.value).strip() for cell in cells[:len(HEADERS)]])
                reference = cells[-1].value if has_figma_column else None
                if reference is not None and (not isinstance(reference, str) or reference.strip()):
                    if step["type"] != "checkpoint":
                        raise ValueError("Figma PNG is only used for the checkpoint action.")
                    if not isinstance(reference, str) or Path(reference.strip()).suffix.lower() != ".png":
                        raise ValueError("Enter a local .png filename or path in Figma PNG.")
                    references[step["id"]] = reference.strip()
                if step["type"] == "type_text":
                    step["text"] = str(cells[4].value)
                if step["type"] == "checkpoint":
                    checkpoint = step["id"].lower()
                    if checkpoint in checkpoints:
                        raise ValueError("Use a unique checkpoint ID.")
                    checkpoints.add(checkpoint)
                steps.append(step)
            except ValueError as exc:
                raise ValueError(f"Scenario row {number}: {exc}") from exc
        if not checkpoints:
            raise ValueError("Add at least one checkpoint row.")
        scenario = {"name": name, "platforms": ["android", "ios"] if platform == "both" else [platform], "steps": steps}
        if references:
            scenario["workbookFigmaPngs"] = references
        return scenario
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc
    finally:
        workbook.close()


def expanded_text(value):
    if not isinstance(value, str):
        raise ValueError("Enter text as a string.")
    variables = re.findall(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)", value)
    if any(not os.environ.get(a or b) for a, b in variables):
        raise ValueError("A required scenario environment variable is missing or empty.")
    return os.path.expandvars(value)


def _platforms(values):
    if not isinstance(values, (list, tuple)) or not values or any(x not in ("android", "ios") for x in values):
        raise ValueError("Choose android or ios for each scenario platform.")
    return set(values)


def _validate_step(step, platforms):
    kind = step["type"]
    if kind not in (*ACTIONS, "swipe", "activate_app", "terminate_app", "mapped_relaunch", "mapped_action",
                    "return_to_app", "system_alert", "system_tap"):
        raise ValueError(f"Unsupported action {kind}")
    scope = _platforms(step["platforms"]) if "platforms" in step else platforms
    if not scope <= platforms:
        raise ValueError("Step platform is outside its scenario.")
    for key in ("continueOnFailure", "clear", "secure"):
        if key in step and type(step[key]) is not bool:
            raise ValueError(f"{key} must be true or false.")
    if kind == "type_text":
        expanded_text(step.get("text"))
    if kind in ("activate_app", "terminate_app") and not step.get("appId"):
        raise ValueError("An application ID is required.")
    assertions = step.get("assertions", [])
    if not isinstance(assertions, list) or (assertions and kind != "checkpoint"):
        raise ValueError("Assertions must be a list on a checkpoint.")
    for item in assertions:
        if not isinstance(item, dict) or item.get("type") not in ("text_equals", "enabled", "displayed", "element_present"):
            raise ValueError("Unsupported assertion.")
        if item["type"] in ("enabled", "displayed") and type(item.get("value", True)) is not bool:
            raise ValueError("Use a boolean assertion value.")
        if item["type"] == "text_equals":
            expanded_text(item.get("value"))
    for item in [step, *assertions]:
        for key in ("timeout", "seconds", "durationMs", "settleSeconds", "startX", "startY", "endX", "endY"):
            if key not in item:
                continue
            v = item[key]
            maximum = 1 if key.endswith(("X", "Y")) else 60000 if key == "durationMs" else 3600
            if (type(v) not in (int, float) or not 0 <= v <= maximum or
                    (key == "durationMs" and not v)):
                raise ValueError(f"Invalid {key}.")
        if item is step and kind not in ("tap", "type_text", "wait_for", "return_to_app", "system_tap"):
            continue
        locator = item.get("locator")
        for system in scope:
            spec = locator.get(system, locator) if isinstance(locator, dict) else {}
            if (not isinstance(spec, dict) or spec.get("strategy") not in LOCATORS
                    or not isinstance(spec.get("value"), str) or not spec["value"].strip()
                    or spec["strategy"].startswith("ios_" if system == "android" else "android_")):
                raise ValueError(f"Provide a valid {system} locator.")


def read_scenario(path):
    path = Path(path)
    scenario = _load_excel(path) if path.suffix.lower() == ".xlsx" else json.loads(path.read_text(encoding="utf-8"))
    if isinstance(scenario, dict) and isinstance(scenario.get("steps"), list):
        validate_scenario(scenario)
    return scenario


def validate_artifact_paths(scenarios):
    """Reject duplicate or unsafe names before opening an Appium session."""
    names, assets = set(), set()
    for scenario in scenarios:
        if not isinstance(scenario, dict) or not isinstance(scenario.get("steps"), list):
            raise ValueError("A scenario needs a name and a list of steps.")
        name = _identifier(scenario.get("name"), "Scenario name")
        if name.casefold() in names:
            raise ValueError(f"Duplicate scenario name: {name!r}")
        names.add(name.casefold())
        platforms = _platforms(scenario.get("platforms", ("android", "ios")))
        validate_scenario(scenario)
        for step in scenario["steps"]:
            if not isinstance(step, dict) or not isinstance(step.get("type"), str):
                raise ValueError(f"Invalid step in scenario {name!r}")
            _validate_step(step, platforms)
            if step["type"] != "checkpoint":
                continue
            checkpoint = _identifier(step.get("id"), f"Checkpoint ID in {name!r}")
            applicable = platforms.intersection(step.get("platforms") or platforms)
            checkpoint_assets = {(platform, f"{name}__{checkpoint}".casefold()) for platform in applicable}
            if checkpoint_assets & assets:
                raise ValueError(f"Duplicate checkpoint in {name!r}: {checkpoint!r}")
            assets.update(checkpoint_assets)
