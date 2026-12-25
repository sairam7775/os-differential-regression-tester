"""Verified mini Link+ menu containers for Android keep-open observation only."""

import re

from osdiff import crawler

PACKAGE = "com.fujifilm.instaxminiLink"
_PREFIX = "com.fujifilm.instaxbod.linkplus.ui."
HOME = _PREFIX + "topscreen.LinkPlusTopScreenActivity"
PRINT_MENU = _PREFIX + "editableprint.LinkPlusEditablePrintActivity"
CAMERA_MENU = _PREFIX + "camera.LinkPlusCameraOptionsActivity"
SIMULATION = _PREFIX + "simulation.LinkPlusSimulationActivity"
HISTORY = _PREFIX + "printhistory.LinkPlusPrintHistoryGuidanceActivity"
COLLAGE = _PREFIX + "collageprint.LinkPlusLayoutSelectionActivity"
FRAME = _PREFIX + "frameprint.LinkPlusTemplateSelectionActivity"
MATCH = _PREFIX + "camera.LinkPlusCompatibilityIntroActivity"
BOOTH = "com.fujifilm.photobooth.view.LinkPlusPhotoBoothGuidanceActivity"
CLICK = "com.fujifilm.komadori.linkplus.view.LinkPlusKomadoriGuidanceActivity"

# Source activity -> parent ID -> (menu name, destination, expected child IDs).
# The central buttonPrint and the camera shutter are never navigation controls.
_MENU = {
    HOME: {
        "layoutEditablePrint": ("Editable Print", PRINT_MENU, ("buttonEditablePrint", "textEditablePrint")),
        "layoutSimulation": ("Simulation", SIMULATION, ("buttonSimulation", "textSimulation")),
        "layoutCamera": ("Camera", CAMERA_MENU, ("buttonCamera", "textCamera")),
        "layoutHistory": ("Print History", HISTORY, ("buttonHistory", "textHistory")),
    },
    PRINT_MENU: {
        "cvCollagePrint": ("Collage Print", COLLAGE, ("collageText",)),
        "cvFramePrint": ("Frame Print", FRAME, ("ivFramePrint", "frameText")),
    },
    CAMERA_MENU: {
        "cvInstaxAir": ("Photo Booth", BOOTH, ()),
        "cvClickToCollage": ("Click to Collage", CLICK, ("imageViewClickToCollage", "tvClickToCollage")),
        "cvMatchTest": ("Match Test", MATCH, ("imageViewMatchTest", "hi")),
    },
}
TITLES = {target: name for menu in _MENU.values() for name, target, _ in menu.values() if target}
# Keep the introduction or template chooser open for observation only. Continuing
# could enable a camera preview, select media or complete a first-use tutorial.
OBSERVE_ONLY = {BOOTH, CLICK, MATCH, FRAME, COLLAGE, SIMULATION}


def menu_route(node, activity, deny_keywords):
    """Require a passive, uniquely identified tile, including its child labels."""
    prefix = PACKAGE + ":id/"
    rid = node.get("resource-id", "")
    route = _MENU.get(activity, {}).get(rid.removeprefix(prefix))
    if not route or not rid.startswith(prefix) or node.get("package") != PACKAGE:
        return None
    name, destination, expected_ids = route
    role = "android.view.ViewGroup" if activity == HOME else "android.widget.FrameLayout"
    if (node.get("class") != role or node.get("text") or node.get("content-desc")
            or node.get("clickable") != "true" or node.get("enabled") != "true"):
        return None
    ids, labels, roles = [], [], []
    for child in node.iter():
        if any(crawler._truthy(child.get(attr)) for attr in ("long-clickable", "checkable", "scrollable")):
            return None
        if child is node:
            continue
        if (child.get("package") != PACKAGE or crawler._truthy(child.get("clickable"))
                or child.get("displayed") == "false"
                or child.get("class") not in {"android.widget.ImageView", "android.widget.TextView",
                                              "android.view.ViewGroup"}
                or child.get("content-desc", "") not in {"", "instax mini Link"}):
            return None
        roles.append(child.get("class"))
        if child.get("resource-id"):
            ids.append(child.get("resource-id"))
        if child.get("text"):
            labels.append(" ".join(child.get("text").split()))
    if ids != [prefix + value for value in expected_ids]:
        return None
    caption = "History" if destination == HISTORY else name
    if labels != ([caption] if expected_ids else []):
        return None
    if destination == BOOTH and roles != ["android.view.ViewGroup", "android.widget.ImageView",
                                          "android.widget.ImageView"]:
        return None
    # The shipped Print keyword describes a job, while the exact containers
    # above lead to a chooser. Retain any additional local exclusions.
    values = [rid, *ids, name, *labels]
    words = " ".join(map(crawler._words, values))
    if any(pattern != r"\bprint\b" and (re.search(pattern, words, re.I)
                                       or re.search(pattern, " ".join(values), re.I))
           for pattern in deny_keywords):
        return None
    return name, destination
