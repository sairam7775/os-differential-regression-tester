"""Map reachable native UI states and record guarded scenarios for review."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter, deque
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from xml.etree import ElementTree

from selenium.common.exceptions import TimeoutException

from osdiff import crawler, mini_link
from osdiff.crawler import _navigation_label, _words
from osdiff.fsutil import redact_values, write_json
from osdiff.runner import _launch_installed, _save_verified_screenshot, _stop_installed

_APP = "${APP_ID}"
INPUT_PREFIX = "OSDIFF_MAPPING_INPUT "
_IOS_TAPS = {"XCUIElementTypeButton", "XCUIElementTypeCell", "XCUIElementTypeLink", "XCUIElementTypeTab"}
_IOS_SCROLLS = {"XCUIElementTypeTable", "XCUIElementTypeScrollView", "XCUIElementTypeCollectionView"}
_IOS_OTHER = {"XCUIElementTypeSwitch", "XCUIElementTypeSlider", "XCUIElementTypePickerWheel",
              "XCUIElementTypeSegmentedControl", "XCUIElementTypeImage"}
_RADIO_ROLES = {"android.widget.RadioButton", "XCUIElementTypeRadioButton"}
_CONTINUE_CHOICES = {"next", "continue", "proceed", "ok", "done", "confirm", "save"}
_CONSENT_CHOICE = re.compile(r"\b(?:agree|consent|accept|decline|allow (?:log|data) collection)\b")
_PRIVACY_HEADING = re.compile(r"\b(?:privacy (?:policy|notice|settings)|terms (?:and conditions|of use|of service))\b")
_REGION_HEADING = re.compile(r"\b(?:set|choose|select) (?:your )?(?:location|region|country)\b")
_ANDROID_CHROME = {"com.android.systemui"}
_ANDROID_PAGERS = {"androidx.viewpager.widget.ViewPager", "android.support.v4.view.ViewPager"}
_ANDROID_HORIZONTAL = _ANDROID_PAGERS | {"android.widget.HorizontalScrollView"}
_PAGER_GESTURES = {"swipe_left", "swipe_right"}
_GESTURES = {"scroll_down": "Scroll down", "swipe_left": "Swipe left", "swipe_right": "Swipe right"}
_STATE_ATTRS = ("class", "type", "resource-id", "content-desc", "name", "label", "text", "value",
                "selected", "checked", "enabled", "clickable", "scrollable")
_COVERAGE_NOTE = (
    "Comparison of reviewed navigation paths from a partial screen map. Relaunch preserves app data. "
    "Screens outside the observed device state and blocked or unexplored controls remain unverified."
)


class MappingBlocked(RuntimeError):
    """A navigation or screen check that cannot be verified safely."""


class MappingStopped(Exception):
    """The operator ended mapping while the worker was waiting for input."""


class _HierarchyPending(MappingBlocked):
    """The selected app is active, but its hierarchy is still changing or empty."""


class _UserActionRequired(MappingBlocked):
    """The baseline device needs an operator before navigation can continue."""

    def __init__(self, message, gate=None):
        super().__init__(message)
        self.gate = gate


class _OutsideBaseline(_UserActionRequired):
    """The baseline is not the active app, including during launch."""


@dataclass
class Snapshot:
    fingerprint: str
    markers: dict[str, int]
    headings: tuple[str, ...]
    controls: list[dict]
    splash: bool
    pager_pages: dict[str, str]
    pager_buttons: dict[tuple[str, str], str]
    user_action: str | None = None
    user_gate: str | None = None
    activity: str = ""


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def scenario_digest(scenario):
    return _digest({key: value for key, value in scenario.items() if key != "review"})


def validate_review(scenario, *, platform=None, app_id=None):
    """Fail before device actions if a generated scenario lacks matching approval."""
    mapped_step = any(step.get("type") in {"mapped_relaunch", "mapped_action"} or "mappedScreen" in step
                      for step in scenario.get("steps", []) if isinstance(step, dict))
    if "screenMap" not in scenario and not mapped_step:
        return
    review = scenario.get("review")
    mapping = scenario.get("screenMap")
    if isinstance(mapping, dict) and mapping.get("replayVerified") is False:
        raise ValueError("A keep-open map records observed screens and cannot be replayed from launch.")
    if (not isinstance(mapping, dict) or mapping.get("version") != 1 or not mapping.get("screens")
            or not isinstance(review, dict) or review.get("status") != "approved"
            or review.get("digest") != scenario_digest(scenario)):
        raise ValueError("Generated scenario needs a matching screen map approval in the dashboard.")
    if ((platform and mapping.get("platform") != platform) or (app_id and mapping.get("appId") != app_id)
            or mapping.get("platform") not in {"android", "ios"} or not mapping.get("appId")
            or scenario.get("platforms") != [mapping["platform"]]):
        raise ValueError("The approved map must match the baseline app and platform.")
    try:
        screens = mapping["screens"]
        by_id = {row["id"]: row for row in screens}
        if len(by_id) != len(screens) or screens[0]["path"]:
            raise ValueError
        fingerprints = [row["match"]["fingerprint"] for row in screens]
        if (any(not isinstance(key, str) or not key for key in fingerprints)
                or len(set(fingerprints)) != len(screens)):
            raise ValueError
        for row in screens:
            if (not isinstance(row["controls"], list) or not isinstance(row["path"], list)
                    or not isinstance(row["id"], str) or not row["id"]):
                raise ValueError
            current = screens[0]["id"]
            for ref in row["path"]:
                index = ref["control"]
                if (set(ref) != {"control", "screen", "label"} or ref["screen"] != current
                        or type(index) is not int or index < 0):
                    raise ValueError
                control = by_id[current]["controls"][index]
                if control["label"] != ref["label"]:
                    raise ValueError
                current = control["destination"]
            if current != row["id"]:
                raise ValueError
            for control in row["controls"]:
                if control.get("destination") is not None and (
                        control["destination"] not in by_id or control.get("status") not in {"mapped", "unchanged"}
                        or control.get("kind") not in {"tap", *_GESTURES} or not control.get("identity")):
                    raise ValueError
        if scenario["steps"] != _steps(screens):
            raise ValueError
    except (IndexError, TypeError, KeyError, AttributeError, ValueError) as exc:
        raise ValueError("Map approval requires valid routes and the original generated steps.") from exc


def _portable(attrs, app_id):
    attrs = dict(attrs)
    if attrs.get("package") == app_id:
        attrs["package"] = _APP
    if attrs.get("resource-id", "").startswith(app_id + ":id/"):
        attrs["resource-id"] = _APP + attrs["resource-id"][len(app_id):]
    return attrs


class _RoutePriority(IntEnum):
    MENU = 0
    NEW_TAP = 1
    SCROLL = 2
    GUIDE = 3
    SWIPE = 4
    REPEATED = 5
    RETURN = 6


def _navigation_priority(control, inherited, pager_buttons):
    """Prefer fresh routes, with native pager arrows before equivalent swipes."""
    if control["kind"] == "scroll_down":
        return _RoutePriority.SCROLL
    if control["kind"] != "tap":
        return _RoutePriority.SWIPE
    if control["identity"] in pager_buttons:
        return _RoutePriority.GUIDE
    label = _words(control["label"].rsplit(":id/", 1)[-1])
    words = set(label.split())
    if words & {"home", "back", "close", "cancel", "戻る", "閉じる"} or label == "navigate up":
        return _RoutePriority.RETURN
    if control["identity"] in inherited:
        return _RoutePriority.REPEATED
    if words & {"help", "tutorial", "walkthrough", "ヘルプ"}:
        return _RoutePriority.GUIDE
    if words & {"settings", "menu", "preferences", "appearance", "設定", "メニュー", "外観"}:
        return _RoutePriority.MENU
    return _RoutePriority.NEW_TAP


def _ranked_controls(state, path, screens):
    """Defer repeated navigation and returns across the whole discovery queue."""
    inherited = {item["identity"] for ref in path for item in screens[ref["screen"]]["controls"]
                 if item["kind"] == "tap" and item["status"] != "blocked"}
    candidates = []
    for index, item in enumerate(state.controls):
        if item["status"] != "unexplored":
            continue
        rank = _navigation_priority(item, inherited, state.pager_buttons.values())
        candidates.append((rank, index, item))
    return sorted(candidates)


def _row_label(node, visible_nodes):
    """Find a single label belonging to an Android tap target, never a nested action."""
    labels = set()
    for child in node.iter():
        if child is node or child not in visible_nodes:
            continue
        if (crawler._is_input("android", child.attrib)
                or any(crawler._truthy(child.get(key)) for key in ("clickable", "checkable", "long-clickable"))):
            return None
        for key in ("text", "content-desc"):
            if child.get(key, "").strip():
                labels.add((key, child.get(key)))
    return next(iter(labels)) if len(labels) == 1 else None


def _labels(platform, attrs):
    if platform == "ios":
        return [attrs.get("label", ""), attrs.get("name", ""), attrs.get("value", "")]
    return [attrs.get("text", ""), attrs.get("content-desc", ""), attrs.get("resource-id", "").rsplit(":id/", 1)[-1]]


def _app_policy(cfg, app_id):
    return {**cfg, "reviewedNavigation": cfg.get("screenMapNavigation", {}).get(app_id, []),
            "externalRoutes": cfg.get("screenMapExternalRoutes", {}).get(app_id, []),
            "pagerNavigation": cfg.get("screenMapPagerButtons", {}).get(app_id, {})}


def _exclude_external_routes(state, path, cfg):
    labels = [ref["label"] for ref in path]
    for control in state.controls:
        if control["status"] != "unexplored" or control["kind"] != "tap":
            continue
        route = [*labels, control["label"]]
        if any(suffix and route[-len(suffix):] == suffix for suffix in cfg.get("externalRoutes", [])):
            control.update(status="blocked", reason="This route opens an external app")


def _denied(labels, cfg):
    return crawler.navigation_denial(labels, cfg)


def _assisted_topic(label):
    # A matching word in a destructive action or an unrelated resource ID is insufficient.
    name = _words(label.rsplit(":id/", 1)[-1])
    name = re.sub(r"^(?:btn|button|cv|image view|layout) ", "", name)
    name = re.sub(r"^(?:open|show|view|go to) ", "", name)
    name = re.sub(r" (?:btn|button|icon|row|menu|screen)$", "", name)
    if re.fullmatch(r"bluetooth(?: settings| devices)?|pairing settings|print(?:er)? settings|connection settings|"
                    r"ペアリング設定|接続設定|プリンター設定|プリント設定|bluetooth設定", name):
        return "Bluetooth or printer settings"
    if re.fullmatch(r"(?:instax |virtual )?(?:camera|photo ?booth|qr scanner)|カメラ|撮影画面", name):
        return "camera or photo booth"
    if re.fullmatch(r"photo picker|file picker|choose file|files?|select photos?|choose photos?|"
                    r"gallery|album|(?:simple|frame|collage|ar) print|instax tune|写真選択|アルバム|ファイル選択", name):
        return "media selection or layout"
    return None


def _conflicting_action(value, cfg):
    # Check nested action labels even when the container has a known navigation ID.
    if _assisted_topic(value):
        return False
    return bool(_denied([value], cfg) or re.search(
        r"\b(?:unpair|disconnect|delet|forget|purchas|upload|shutter|buy|sav|send|order)\w*\b|"
        r"シャッター|撮影|送信|保存|切断|解除|注文", _words(value)))


def _control(platform, attrs, kind, cfg, secrets, *, blocked=None, descendants=(), row_label=None, menu=None):
    label = crawler._label(platform, attrs) or "Unnamed control"
    locators = [locator for locator in crawler._locators(platform, attrs)
                if locator["strategy"] != "class_name"]
    bounds = crawler._bounds_android(attrs.get("bounds")) if platform == "android" else crawler._bounds_ios(attrs)
    labels = _labels(platform, attrs)
    parent_identity = crawler._control_identity(platform, attrs)
    identity = parent_identity
    if row_label:
        key, label = row_label
        labels = [label, *labels[1:]]
        # Repeated list rows often share an ID or expose only a generic parent class.
        xpath = f'//*[@{key}={crawler._xpath_literal(label)}]/ancestor::*[@clickable="true"][1]'
        locators = [{"strategy": "xpath", "value": xpath}]
        identity = _digest((identity, row_label))
    if not blocked and (not bounds or attrs.get("enabled") == "false"):
        blocked = "Control is disabled or outside the visible area"
    if not menu and cfg.get("assistMapping") and kind == "tap" and not blocked and _assisted_topic(label):
        # An innocuous title can hide an action in its ID, secondary label or child.
        extra = (value for value in (*labels, *descendants) if value and value != label)
        if any(_conflicting_action(value, cfg) for value in extra):
            blocked = "Control contains an excluded action"
    if kind == "tap" and not blocked:
        visible_labels = labels[:2] if platform == "android" else labels[:1]
        navigation_labels = [value for value in visible_labels if value] or labels
        reviewed = next((entry for entry in cfg.get("reviewedNavigation", [])
                         if entry.get("strategy") in {"id", "accessibility_id"}
                         and {"strategy": entry["strategy"], "value": entry.get("value")} in locators), None)
        if menu:
            label = menu[0]
        elif _denied([*labels, *descendants], cfg):
            blocked = "Action is excluded by the navigation policy"
        elif (reviewed is None and row_label != ("text", "Light mode / Dark mode")
              and not any(_navigation_label(value) for value in navigation_labels)):
            blocked = "Navigation intent could not be verified"
        elif not locators:
            blocked = "No stable locator"
        elif reviewed and reviewed.get("label"):
            label = reviewed["label"]
    safe_locators = [loc for loc in locators if redact_values(loc["value"], secrets) == loc["value"]]
    if not blocked and kind == "tap" and not safe_locators:
        blocked = "Locator contains a configured private value"
    if kind in _GESTURES:
        label = _GESTURES[kind] + " · " + label
    return {
        "label": redact_values(label, secrets)[:200], "kind": kind, "bounds": bounds,
        "role": attrs.get("class") or attrs.get("type"),
        "locators": safe_locators, "identity": identity,
        **({"menuDestination": menu[1]} if menu and not blocked else {}),
        **({"parentIdentity": parent_identity} if row_label else {}),
        "status": "blocked" if blocked else "unexplored", "reason": blocked,
    }


def _require_unlocked(driver, platform):
    if platform == "android" and driver.is_locked():
        raise _UserActionRequired("Android device is locked. Unlock it and keep the screen awake before retrying.", "locked")


def _foreground(driver, platform, app_id):
    context = crawler._foreground_context(driver, platform)
    if context.get("package" if platform == "android" else "bundleId") != app_id:
        _require_unlocked(driver, platform)
        raise _OutsideBaseline("The baseline app lost the foreground. If a system prompt or picker is open, complete or dismiss it on the device, then return to the baseline app.", "foreground")
    activity = context.get("activity") or ""
    return activity.removeprefix(app_id + ".") if platform == "android" else ""


def _nodes(root, platform, app_id):
    """Track ownership and surfaces without acting on the system or inside opaque views."""
    ios_apps = sum(node.get("type", node.tag) == "XCUIElementTypeApplication" for node in root.iter())
    system_overlay = False
    if platform == "android":
        packages = {node.get("package") for node in root.iter() if node.get("package")}
        system_overlay = bool(packages - {app_id} - _ANDROID_CHROME)
    elif ios_apps > 1:
        system_overlay = True

    def visit(node, depth, owner, surface):
        attrs = node.attrib
        owner = attrs.get("package") or owner
        if attrs.get("visible") == "false" or attrs.get("displayed") == "false":
            return
        role = attrs.get("class") or attrs.get("type") or node.tag
        if re.search(r"WebView|SurfaceView|TextureView|GLSurfaceView", role):
            surface = "Web or custom rendered surface"
        if role == "XCUIElementTypeAlert":
            surface = "Alert requires review"
        if platform == "ios" or owner == app_id:
            yield node, depth, role, surface
        for child in node:
            yield from visit(child, depth + 1, owner, surface)

    overlay = "System or external controls are present" if system_overlay else None
    return visit(root, 0, None, overlay), overlay


def _pager_pages(activity, rows, pagers):
    """Identify visible pager content independently of controls outside the pager."""
    pages = {}
    for identity, start in pagers:
        depth = rows[start][0]
        children = []
        for child in rows[start + 1:]:
            if child[0] <= depth:
                break
            children.append(child)
        if any(values.get("text") or values.get("content-desc") for _, _, values in children):
            pages[identity] = _digest((activity, rows[start], children))
    return pages


def _pager_buttons(controls, navigator):
    """Bind configured pager arrows to uniquely identified, eligible native taps."""
    if not navigator:
        return {}
    pairs = {}
    for gesture in controls:
        if (gesture["kind"] not in _PAGER_GESTURES or gesture["status"] != "unexplored"
                or gesture["role"] not in _ANDROID_PAGERS):
            continue
        pager = next((loc["value"] for loc in gesture["locators"] if loc["strategy"] == "id"), None)
        button = navigator.get(pager, {}).get(gesture["kind"])
        if not button:
            continue
        locator = {"strategy": "id", "value": button}
        taps = [control for control in controls if control["kind"] == "tap" and control["status"] == "unexplored"
                and locator in control["locators"]]
        if len(taps) == 1:
            pairs[gesture["kind"], gesture["identity"]] = taps[0]["identity"]
    counts = Counter(pairs.values())
    return {key: button for key, button in pairs.items() if counts[button] == 1}


def _choice_gate(nodes, platform):
    """Recognize a visible consent or onboarding choice without choosing a value."""
    visible = [(node.attrib, role) for node, _, role, _ in nodes]
    choices = [attrs for attrs, role in visible if role in _RADIO_ROLES]
    # A disabled continuation button still describes the action this screen requires.
    buttons = [attrs for attrs, role in visible
               if role in _IOS_TAPS or role == "android.widget.Button" or crawler._truthy(attrs.get("clickable"))]
    button_labels = {_words(label) for attrs in buttons for label in _labels(platform, attrs) if label}
    has_continue = bool(button_labels & _CONTINUE_CHOICES)
    labels = [_words(label) for attrs, _ in visible for label in _labels(platform, attrs)[:2] if label]
    has_consent = any(_CONSENT_CHOICE.search(label) for label in button_labels)
    if any(_PRIVACY_HEADING.search(label) for label in labels) and (has_consent or (choices and has_continue)):
        return "privacy", "Review the privacy or terms choices on the baseline device and select the response you intend to test."
    if choices and has_continue and any(_REGION_HEADING.search(label) for label in labels):
        return "region", "Review the test region on the baseline device. Select the intended region and continue, or dismiss the picker to leave it unchanged."
    if choices and has_continue and not any(_navigation_label(label) for label in button_labels):
        choice_key = _digest([_labels(platform, attrs) for attrs in choices])
        return choice_key, "This screen needs a selection. Choose the intended option on the baseline device and continue in the app."
    return None, None


def _banner_nodes(nodes, app_id, activity, banner):
    """Isolate a known rotating Home pager only during keep-open observation."""
    if not banner or activity != banner["activity"]:
        return set()
    ids = [(node, role, _portable(node.attrib, app_id).get("resource-id"))
           for node, _, role, surface in nodes if not surface]
    pagers = [node for node, role, key in ids if role in _ANDROID_PAGERS and key == banner["pager"]]
    if len(pagers) != 1 or not any(key == banner["anchor"] for _, _, key in ids):
        return set()
    banner_nodes = set(pagers[0].iter())
    # The caption is a sibling of the pager and disappears on image-only slides.
    banner_nodes.update(node for node, role, key in ids if key and key == banner.get("caption")
                        and role == "android.widget.TextView" and not crawler._truthy(node.get("clickable")))
    return banner_nodes


def snapshot(driver, platform, app_id, cfg, secrets):
    activity = _foreground(driver, platform, app_id)
    root = crawler._xml_root(driver.page_source)
    if root is None:
        raise _HierarchyPending("Native hierarchy could not be read.")
    if _foreground(driver, platform, app_id) != activity:
        raise _HierarchyPending("App screen changed while the hierarchy was read.")
    nodes, overlay = _nodes(root, platform, app_id)
    nodes = list(nodes)
    link_plus = platform == "android" and app_id == mini_link.PACKAGE and cfg.get("_linkPlusMenus")
    visible_nodes = {node for node, _, _, surface in nodes if not surface}
    user_action = None
    user_gate = None
    permission_window = any(node.get("package", "").endswith(".permissioncontroller") for node in root.iter())
    native_alert = any(role == "XCUIElementTypeAlert" or node.get("resource-id") == "android:id/alertTitle"
                       for node, _, role, _ in nodes)
    if permission_window:
        user_gate = "permission"
        user_action = "A permission prompt needs your response. Choose the intended option on the baseline device."
    else:
        user_gate, user_action = _choice_gate(nodes, platform)
        if not user_action and (overlay or native_alert):
            user_gate = "dialog"
            user_action = "A dialog or system screen needs your input. Complete or dismiss it on the baseline device, then return to the app."
    visible_pagers = {_portable(node.attrib, app_id).get("resource-id") for node, _, role, surface in nodes
                      if role in _ANDROID_PAGERS and not surface and crawler._is_scrollable(platform, node.attrib)}
    cfg = {**cfg, "reviewedNavigation": [entry for entry in cfg.get("reviewedNavigation", [])
                                        if not entry.get("pager") or entry["pager"] in visible_pagers]}
    patterns = [re.compile(pattern) for pattern in cfg.get("fingerprintIgnorePatterns", [])]
    rows, controls, headings, markers = [], [], [], {}
    pagers = []
    if overlay:
        controls.append({"kind": "surface", "label": "System or external UI", "status": "blocked", "reason": overlay})
    if activity:
        markers[_digest(("activity", activity))] = 3

    banner_nodes = _banner_nodes(nodes, app_id, activity, cfg.get("rotatingBanner"))
    for node, depth, role, surface in nodes:
        attrs = _portable(node.attrib, app_id)
        if node in banner_nodes:
            # Inventory the changing controls but never navigate or match by slide.
            if crawler._truthy(attrs.get("clickable")) or crawler._is_scrollable(platform, attrs):
                controls.append(_control(platform, attrs, "surface", cfg, secrets,
                                         blocked="Rotating banner excluded from automatic navigation"))
            continue
        if platform == "ios" and role in {"AppiumAUT", "XCUIElementTypeApplication"}:
            continue
        input_field = crawler._is_input(platform, attrs) or role in {"XCUIElementTypeTextView", "XCUIElementTypeSearchField"}
        if input_field:
            attrs = {key: value for key, value in attrs.items() if key not in {"text", "value"}}
        values = {}
        for key in _STATE_ATTRS:
            if attrs.get(key):
                value = redact_values(attrs[key], secrets)
                for pattern in patterns:
                    value = pattern.sub("<dynamic>", value)
                values[key] = value
        rows.append((depth, role, values))
        nav_state = attrs.get("selected") == "true" or attrs.get("checked") == "true"
        for key in ("resource-id", "name", "content-desc", "label", "text"):
            value = values.get(key)
            if value and not input_field and not surface and "<REDACTED>" not in value:
                markers[_digest((key, value, nav_state))] = 2 if key == "resource-id" else 1
        title = values.get("text") or values.get("label") or values.get("name")
        if title and not input_field and ("Text" in role or "NavigationBar" in role):
            title_id = attrs.get("resource-id", "").lower()
            priority = 0 if "title" in title_id or "NavigationBar" in role else 1
            if title_id.startswith("android:id/action_bar"):
                priority = 2
            headings.append((priority, title))

        if input_field:
            controls.append(_control(platform, attrs, "input", cfg, secrets,
                                     blocked=surface or "Input requires prepared test data"))
            continue
        if role in _RADIO_ROLES:
            controls.append(_control(platform, attrs, "radio", cfg, secrets,
                                     blocked=surface or "Radio choice requires operator input"))
            continue
        android_click = platform == "android" and crawler._truthy(attrs.get("clickable"))
        android_other = platform == "android" and any(crawler._truthy(attrs.get(key)) for key in ("checkable", "long-clickable"))
        ios_click = platform == "ios" and role in _IOS_TAPS
        if android_click or ios_click or android_other or role in _IOS_OTHER:
            blocked = surface
            if (not (android_click or ios_click) or crawler._truthy(attrs.get("checkable"))):
                blocked = blocked or "Control may change data or needs a different gesture"
            descriptors = [label for child in node.iter() if child is not node and not crawler._is_input(platform, child.attrib)
                           for label in _labels(platform, child.attrib) if label]
            row_label = None
            if android_click and not attrs.get("text") and not attrs.get("content-desc"):
                row_label = _row_label(node, visible_nodes)
                # Preserve existing stable, reviewed resource-ID routes.
                if row_label and attrs.get("resource-id") and (
                        _navigation_label(_labels(platform, attrs)[2]) or any(
                            entry.get("strategy") == "id" and entry.get("value") == attrs["resource-id"]
                            for entry in cfg["reviewedNavigation"])):
                    row_label = None
            menu = None
            if link_plus and not blocked:
                menu = mini_link.menu_route(node, activity, cfg.get("denyKeywords", ()))
            controls.append(_control(platform, attrs, "tap", cfg, secrets, blocked=blocked,
                                     descendants=descriptors, row_label=None if menu else row_label, menu=menu))

        scrollable = crawler._is_scrollable(platform, attrs) if platform == "android" else role in _IOS_SCROLLS
        if scrollable:
            blocked = surface or (None if cfg.get("enableScrolling", True) else "Scrolling is disabled")
            gestures = ("swipe_left", "swipe_right") if role in _ANDROID_HORIZONTAL else ("scroll_down",)
            if role in _ANDROID_PAGERS and not blocked:
                pagers.append((crawler._control_identity(platform, attrs), len(rows) - 1))
            for gesture in gestures:
                controls.append(_control(platform, attrs, gesture, cfg, secrets, blocked=blocked))
        elif surface and re.search(r"WebView|SurfaceView|TextureView|GLSurfaceView|XCUIElementTypeAlert", role):
            controls.append(_control(platform, attrs, "surface", cfg, secrets, blocked=surface))

    if not rows:
        _require_unlocked(driver, platform)
        if user_action:
            raise _UserActionRequired(user_action, user_gate)
        if overlay:
            raise MappingBlocked(overlay)
        raise _HierarchyPending("No native hierarchy for the selected app was exposed.")
    identities = Counter((control["kind"], control.get("identity")) for control in controls)
    for control in controls:
        if control["status"] == "unexplored" and identities[(control["kind"], control["identity"])] > 1:
            control.update(status="blocked", reason="More than one control has the same identity")
    titles = tuple(dict.fromkeys(title for _, title in sorted(headings, key=lambda entry: entry[0])))
    if link_plus and activity in mini_link.TITLES:
        titles = (mini_link.TITLES[activity],)
    if banner_nodes:
        titles = ("Home",)
    splash = bool(re.search(r"splash(?:screen)?(?:activity)?$", activity, re.I))
    return Snapshot(_digest((activity, rows)), markers, titles or (activity or "Native screen",), controls, splash,
                    _pager_pages(activity, rows, pagers), _pager_buttons(controls, cfg.get("pagerNavigation", {})),
                    user_action, user_gate, activity)


def _tap(driver, platform, app_id, control, cfg):
    for locator in control["locators"]:
        value = locator["value"]
        if platform == "android" and locator["strategy"] == "id" and value.startswith(_APP + ":id/"):
            value = app_id + value[len(_APP):]
        bound = {**locator, "value": value}
        matches = []
        for element in crawler._find_elements(driver, bound):
            attrs = {key: str(element.get_attribute(key) or "") for key in crawler.CONTROL_ATTRIBUTES[platform]}
            identity = crawler._control_identity(platform, _portable(attrs, app_id))
            if identity == control.get("parentIdentity", control["identity"]):
                matches.append((element, attrs))
        if len(matches) > 1:
            break
        if matches:
            element, attrs = matches[0]
            if control.get("menuDestination"):
                # A live ID alone cannot distinguish a menu from a changed action.
                fresh = snapshot(driver, platform, app_id, cfg, ())
                matches_menu = [item for item in fresh.controls if item["status"] == "unexplored"
                                and item.get("identity") == control["identity"]
                                and item.get("menuDestination") == control["menuDestination"]]
                if fresh.user_action or len(matches_menu) != 1 or _foreground(driver, platform, app_id) != fresh.activity:
                    break
            elif _denied(_labels(platform, attrs), cfg):
                break
            if (not element.is_displayed() or not element.is_enabled()
                    or (platform == "android" and not crawler._truthy(element.get_attribute("clickable")))):
                break
            _foreground(driver, platform, app_id)
            element.click()
            return
    raise MappingBlocked("Live control was missing, ambiguous, disabled, or excluded by policy.")


def _scroll(driver, bounds, kind):
    size = driver.get_window_size()
    x0, y0 = max(0, bounds["x"]), max(0, bounds["y"])
    x1 = min(size["width"], bounds["x"] + bounds["width"])
    y1 = min(size["height"], bounds["y"] + bounds["height"])
    if x1 - x0 < 20 or y1 - y0 < 32:
        raise MappingBlocked("Scroll container has no usable visible area.")
    if kind in {"swipe_left", "swipe_right"}:
        y = (y0 + y1) // 2
        left, right = x0 + int((x1 - x0) * .24), x0 + int((x1 - x0) * .76)
        start, end = (right, left) if kind == "swipe_left" else (left, right)
        driver.swipe(start, y, end, y, 450)
        return
    x = (x0 + x1) // 2
    bottom, top = y0 + int((y1 - y0) * .78), y0 + int((y1 - y0) * .25)
    start, end = (top, bottom) if kind == "scroll_up" else (bottom, top)
    driver.swipe(x, start, x, end, 450)


def _move(driver, platform, app_id, current, reviewed, cfg):
    kind = reviewed["kind"]
    matching_kinds = {kind}
    if kind == "scroll_down":
        # Old approved maps can still replay the recorded vertical gesture on a pager.
        matching_kinds.add("swipe_left")
    controls = [item for item in current.controls
                if item["kind"] in matching_kinds and item.get("identity") == reviewed["identity"]]
    if len(controls) != 1 or controls[0]["status"] != "unexplored":
        raise MappingBlocked("Reviewed control could not be verified on this screen.")
    control = controls[0]
    _foreground(driver, platform, app_id)
    if kind == "tap":
        # Derive selectors from the verified live hierarchy, including variant namespaces.
        _tap(driver, platform, app_id, control, cfg)
    elif kind in _GESTURES:
        _scroll(driver, control["bounds"], kind)
    else:
        raise MappingBlocked("The reviewed action is outside the navigation policy.")
    time.sleep(float(cfg.get("settleSeconds", .6)))


def _relaunch(driver, platform, app_id, cfg, secrets, activity=None, *, interactive=False):
    """Wait for native controls after relaunch so a startup splash cannot become the root."""
    _require_unlocked(driver, platform)
    _stop_installed(driver, app_id)
    try:
        _launch_installed(driver, platform, app_id, activity=activity)
    except TimeoutException:
        if not interactive:
            raise
        _foreground(driver, platform, app_id)
    time.sleep(float(cfg.get("settleSeconds", .6)))
    timeout = max(0.0, float(cfg.get("screenMapLaunchTimeoutSeconds", 20)))
    deadline = time.monotonic() + timeout
    foreground_deadline = min(deadline, time.monotonic() + 3)
    while True:
        try:
            current = snapshot(driver, platform, app_id, cfg, secrets)
        except _OutsideBaseline as exc:
            remaining = foreground_deadline - time.monotonic()
            if not interactive or remaining <= 0:
                raise
            reason = str(exc)
        except _HierarchyPending as exc:
            reason = str(exc).rstrip(".")
        else:
            if not current.splash and current.controls:
                return current
            reason = ("App stayed on the splash screen" if current.splash
                      else "App exposed no native controls after launch")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MappingBlocked(f"{reason} during the {timeout:g}-second startup wait.")
        time.sleep(min(.4, remaining))


def _read_after_transition(driver, platform, app_id, cfg, secrets):
    """Retry hierarchy reads interrupted by a transition inside the selected app."""
    deadline = time.monotonic() + 5
    while True:
        try:
            return snapshot(driver, platform, app_id, cfg, secrets)
        except _HierarchyPending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(.4, remaining))


def _capture_destination(driver, platform, app_id, cfg, secrets, regions, screenshot, current, seen, *,
                         after_navigation, interactive=False, verify_foreground=None, expected_activity=None):
    """Discard an unstable capture and read the destination again without another tap."""
    attempts = 3 if after_navigation else 1
    for attempt in range(attempts):
        if interactive and current.user_action:
            raise _UserActionRequired(current.user_action, current.user_gate)
        if expected_activity and current.activity != expected_activity:
            raise MappingBlocked("The expected mini Link menu did not open.")
        if current.fingerprint in seen:
            return current

        def confirm_capture():
            if verify_foreground:
                verify_foreground()
            observed = snapshot(driver, platform, app_id, cfg, secrets)
            if interactive and observed.user_action:
                raise _UserActionRequired(observed.user_action, observed.user_gate)
            if observed.fingerprint != current.fingerprint:
                raise _HierarchyPending("App screen changed while its screenshot was captured.")

        try:
            _save_verified_screenshot(driver, screenshot, regions, strict=True, confirm=confirm_capture)
        except _HierarchyPending:
            if attempt + 1 == attempts:
                raise
            time.sleep(float(cfg.get("settleSeconds", .6)))
            current = _read_after_transition(driver, platform, app_id, cfg, secrets)
        else:
            return current


def _screen_spec(current, others):
    """Pick positive markers that distinguish the screen among observed states."""
    candidates = set(current.markers)
    remaining = list(others)
    chosen = []
    while remaining and candidates and len(chosen) < 4:
        marker = max(candidates, key=lambda value: (
            sum(value not in other.markers for other in remaining), current.markers[value], value,
        ))
        if all(marker in other.markers for other in remaining):
            break
        chosen.append(marker)
        remaining = [other for other in remaining if marker in other.markers]
        candidates.remove(marker)
    return {"fingerprint": current.fingerprint, "markers": [] if remaining else chosen}


def _screen_title(current, others):
    shared = {title for other in others for title in other.headings}
    return next((title for title in current.headings if title not in shared), current.headings[0])[:120]


def _steps(screens):
    def journey(path, checkpoint, destination):
        return [
            {"type": "mapped_relaunch"},
            *({"type": "mapped_action", **ref} for ref in path),
            {"type": "checkpoint", "id": checkpoint, "mappedScreen": destination, "settleSeconds": 0},
        ]

    steps = []
    canonical = {tuple((ref["screen"], ref["control"]) for ref in screen["path"]) for screen in screens}
    for screen in screens:
        steps.extend(journey(screen["path"], screen["id"], screen["id"]))
        for index, control in enumerate(screen["controls"]):
            if not control.get("destination"):
                continue
            path = [*screen["path"], {"screen": screen["id"], "control": index, "label": control["label"]}]
            if tuple((ref["screen"], ref["control"]) for ref in path) not in canonical:
                steps.extend(journey(path, f"{screen['id']}_control_{index + 1:03d}", control["destination"]))
    return steps


def _pager_direction(state, control):
    if control["kind"] in _PAGER_GESTURES:
        return control["kind"], control["identity"]
    return next((key for key, button in state.pager_buttons.items() if control["identity"] == button), None)


def _already_navigated(state, control):
    if control["kind"] not in _PAGER_GESTURES:
        return False
    button = state.pager_buttons.get((control["kind"], control["identity"]))
    if button and any(item["kind"] == "tap" and item["identity"] == button
                      and item["status"] == "mapped" for item in state.controls):
        control["reason"] = "The configured native button already reached a destination for this direction"
        return True
    return False


def _pager_attempt(path, screens, states, control):
    """Scope a swipe to its pager page and the route that entered that pager."""
    state = states[path[-1]["screen"]]
    direction = _pager_direction(state, control)
    if not direction:
        return None, False
    kind, identity = direction
    page = state.pager_pages.get(identity)
    if not page:
        return None, False

    directions = set()
    entry = len(path) - 1
    for ref in reversed(path[:entry]):
        previous = screens[ref["screen"]]["controls"][ref["control"]]
        move = _pager_direction(states[ref["screen"]], previous)
        if not move or move[1] != identity:
            break
        directions.add(move[0])
        entry -= 1
    route = tuple((ref["screen"], ref["control"]) for ref in path[:entry])
    return (route, identity, page, kind), len(directions) > 1


def _operator_retry(driver, platform, app_id, cfg, secrets, issue, seen, prompt, route, can_skip):
    """Let consecutive onboarding gates finish before retrying the route from launch."""
    if issue.gate in seen:
        return False, "Device input was still required when the route was retried. " + str(issue)
    while True:
        seen.add(issue.gate)
        if not prompt(str(issue), route, can_skip):
            return False, "User skipped a route that required device input. " + str(issue)
        try:
            current = snapshot(driver, platform, app_id, cfg, secrets)
            next_issue = _UserActionRequired(current.user_action, current.user_gate) if current.user_action else None
        except _UserActionRequired as exc:
            next_issue = exc
        except MappingBlocked:
            next_issue = None
        if not next_issue or not next_issue.gate or next_issue.gate in seen:
            return True, str(issue)
        issue = next_issue


def _mapping_limits(cfg):
    return {key: max(1, int(cfg.get(key, default))) for key, default in (
        ("maxScreens", 120), ("maxDepth", 12), ("maxActionsPerScreen", 24), ("maxTotalPaths", 800),
    )}


def _finish_screens(screens, states, reason):
    for screen in screens.values():
        for control in screen["controls"]:
            if control["status"] == "unexplored" and not control.get("reason"):
                control["reason"] = reason
        current = states[screen["id"]]
        others = [other for key, other in states.items() if key != screen["id"]]
        screen["title"] = _screen_title(current, others)
        if screen["path"] and all(any(title in other.headings for other in others) for title in current.headings):
            entry = screen["path"][-1]
            if entry["label"] and _navigation_label(entry["label"]):
                screen["title"] = entry["label"][:120]
        screen["match"] = _screen_spec(current, others)


def crawl(driver, platform, app_id, out_root, cfg, *, secrets=(), activity=None, regions=(), progress=print,
          request_input=None):
    """Explore discovery routes before repeated navigation with data-preserving relaunch."""
    cfg = _app_policy(cfg, app_id)
    limits = _mapping_limits(cfg)
    screens, seen, states = {}, {}, {}
    tested_pager_actions = set()
    prompted_routes = {}
    # Share one FIFO for fresh taps. Menus lead their siblings without
    # starving shallower routes whenever a new submenu appears.
    queues = {rank: deque() for rank in _RoutePriority if rank != _RoutePriority.MENU}
    queues[_RoutePriority.NEW_TAP].append([])
    attempted = 0
    error = None
    while any(queues.values()) and attempted < limits["maxTotalPaths"] and len(screens) < limits["maxScreens"]:
        queue = next(pending for pending in queues.values() if pending)
        path = queue.popleft()
        incoming = screens[path[-1]["screen"]]["controls"][path[-1]["control"]] if path else None
        if incoming and _already_navigated(states[path[-1]["screen"]], incoming):
            continue
        pager_action, reversed_direction = _pager_attempt(path, screens, states, incoming) if incoming else (None, False)
        if reversed_direction and pager_action in tested_pager_actions:
            incoming["reason"] = "This pager content and swipe direction were already tested before returning here"
            continue
        attempted += 1
        route = " → ".join(["Launch", *(ref["label"] for ref in path)])
        progress(f"Checking path {attempted} · {route}")
        try:
            current = _relaunch(driver, platform, app_id, cfg, secrets, activity, interactive=request_input is not None)
            for ref in path:
                if request_input and current.user_action:
                    raise _UserActionRequired(current.user_action, current.user_gate)
                source = screens[ref["screen"]]
                if current.fingerprint != states[source["id"]].fingerprint:
                    raise MappingBlocked("Earlier screen changed after relaunch or during navigation.")
                _move(driver, platform, app_id, current, source["controls"][ref["control"]], cfg)
                current = _read_after_transition(driver, platform, app_id, cfg, secrets)
            if request_input and current.user_action:
                raise _UserActionRequired(current.user_action, current.user_gate)
            checkpoint = f"screen_{len(screens) + 1:04d}"
            capture = f"screens/{checkpoint}.png"
            try:
                current = _capture_destination(driver, platform, app_id, cfg, secrets, regions,
                                               out_root / capture, current, seen, after_navigation=bool(path),
                                               interactive=request_input is not None)
            except _HierarchyPending:
                if path:
                    raise
                # Re-establish launch before retrying a root capture that changed.
                current = _relaunch(driver, platform, app_id, cfg, secrets, activity, interactive=request_input is not None)
                current = _capture_destination(driver, platform, app_id, cfg, secrets, regions,
                                               out_root / capture, current, seen, after_navigation=False,
                                               interactive=request_input is not None)
            destination = seen.get(current.fingerprint)
            if not destination:
                destination = checkpoint
                _exclude_external_routes(current, path, cfg)
                screen = {"id": destination, "path": path,
                          "capture": capture, "controls": current.controls}
                screens[destination] = screen
                seen[current.fingerprint] = destination
                states[destination] = current
                progress(f"Mapped {len(screens)} screen state(s) after {attempted} path attempt(s).")
                scheduled = 0
                for rank, index, control in _ranked_controls(current, path, screens):
                    if len(path) >= limits["maxDepth"] or scheduled >= limits["maxActionsPerScreen"]:
                        control["reason"] = "Depth or per-screen action limit reached"
                        continue
                    scheduled += 1
                    pending = queues[max(rank, _RoutePriority.NEW_TAP)]
                    pending.append([*path, {"screen": destination, "control": index, "label": control["label"]}])
            if incoming is not None:
                outcome = "unchanged" if destination == path[-1]["screen"] else "mapped"
                incoming.update(status=outcome, destination=destination, reason=None)
                if pager_action:
                    tested_pager_actions.add(pager_action)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, MappingBlocked) else f"Appium action or capture failed ({type(exc).__name__})"
            if request_input and isinstance(exc, _UserActionRequired):
                key = tuple((ref["screen"], ref["control"]) for ref in path)
                try:
                    retry, reason = _operator_retry(driver, platform, app_id, cfg, secrets, exc,
                                                    prompted_routes.setdefault(key, set()), request_input, route, bool(path))
                except MappingStopped as stop:
                    error = str(stop)
                    break
                if retry:
                    if attempted < limits["maxTotalPaths"]:
                        queue.appendleft(path)
                        continue
                    reason = "Path limit reached before the route could be verified after user input."
            if incoming is None:
                error = reason
                break
            incoming.update(status="blocked" if isinstance(exc, MappingBlocked) else "failed", reason=reason)

    _finish_screens(screens, states, "Screen or path limit reached")
    return {
        "version": 1, "appId": app_id, "platform": platform, "screens": list(screens.values()), "error": error,
        "coverageStatus": "PARTIAL", "coverageNote": _COVERAGE_NOTE, "attemptedPaths": attempted,
        "limits": limits, "resetIsolationStatus": "NON_DETERMINISTIC",
    }


def draft_scenario(run_id, mapping):
    return {
        "name": "mapped_" + run_id,
        "description": "Generated from an observed native UI map. Review the paths and coverage before comparison.",
        "platforms": [mapping["platform"]], "screenMap": mapping,
        "steps": _steps(mapping["screens"]) if mapping.get("replayVerified", True) else [],
        "review": {"status": "draft"},
    }


class Playback:
    """Use the reviewed graph as the source of executable actions and screen checks."""

    def __init__(self, driver, platform, runtime, app_id, scenario):
        self.driver = driver
        self.platform = platform
        mapping = scenario["screenMap"]
        self.app_id = app_id or runtime.get("appPackage" if platform == "android" else "bundleId") or mapping["appId"]
        validate_review(scenario, platform=platform, app_id=runtime.get("variantBaselineId") or self.app_id)
        self.cfg = _app_policy(runtime.get("screenMapPolicy", {}), mapping["appId"])
        self.activity = runtime.get("appActivity")
        self.secrets = [runtime["udid"], *(os.getenv(name) for name in runtime.get("sensitiveEnvNames", []))]
        self.screens = {screen["id"]: screen for screen in mapping["screens"]}
        self.by_fingerprint = {screen["match"]["fingerprint"]: screen["id"] for screen in self.screens.values()}

    def relaunch(self):
        _relaunch(self.driver, self.platform, self.app_id, self.cfg, self.secrets, self.activity)

    def require_screen(self, screen_id, *, wait_for_transition=False):
        read_screen = _read_after_transition if wait_for_transition else snapshot
        current = read_screen(self.driver, self.platform, self.app_id, self.cfg, self.secrets)
        if current.user_gate == "permission" or any(control["kind"] == "surface" for control in current.controls):
            raise MappingBlocked(current.user_action or "An external surface is covering the app.")
        if current.splash:
            raise MappingBlocked("App is still on its splash screen.")
        exact = self.by_fingerprint.get(current.fingerprint)
        if exact == screen_id:
            return current
        raise MappingBlocked(f"Could not verify arrival at {screen_id} from the reviewed map.")

    def action(self, step):
        current = self.require_screen(step["screen"], wait_for_transition=True)
        control = self.screens[step["screen"]]["controls"][step["control"]]
        if control["status"] not in {"mapped", "unchanged"} or not control.get("destination"):
            raise MappingBlocked("Only observed actions in the reviewed map can run.")
        _move(self.driver, self.platform, self.app_id, current, control, self.cfg)


def write_coverage(report_root, scenarios, results, *, platforms=None):
    """Carry precheck gaps into the eventual comparison verdict and reports."""
    coverage = {}
    for scenario in scenarios:
        mapping = scenario.get("screenMap")
        if not mapping or (platforms is not None and mapping["platform"] not in platforms):
            continue
        platform = mapping["platform"]
        item = coverage.setdefault(platform, {
            "mode": "reviewed_screen_map", "coverageStatus": "PARTIAL", "coverageNote": _COVERAGE_NOTE,
            "resetIsolationStatus": "NON_DETERMINISTIC", "discoveredBaselineScreens": 0,
            "candidateScreensReproduced": 0, "candidatePathFailures": 0, "blockedUnsafeActions": 0,
            "blockedInputs": 0, "baselineReplayFailures": 0, "unexploredActions": 0,
        })
        screens = mapping["screens"]
        controls = [control for screen in screens for control in screen["controls"]]
        captures = {row["checkpoint"] for row in results if row.get("platform") == platform
                    and row.get("scenario") == scenario["name"] and row.get("images", {}).get("candidate")}
        item["discoveredBaselineScreens"] += len(screens)
        item["candidateScreensReproduced"] += sum(screen["id"] in captures for screen in screens)
        item["candidatePathFailures"] += sum(step["id"] not in captures for step in scenario["steps"] if step["type"] == "checkpoint")
        item["blockedUnsafeActions"] += sum(control["status"] == "blocked" and control["kind"] != "input" for control in controls)
        item["blockedInputs"] += sum(control["kind"] == "input" for control in controls)
        item["baselineReplayFailures"] += sum(control["status"] == "failed" for control in controls)
        item["unexploredActions"] += sum(control["status"] == "unexplored" for control in controls)
    if coverage:
        write_json(Path(report_root) / "coverage.json", coverage)
    return coverage or None
