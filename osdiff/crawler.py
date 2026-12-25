"""Discover baseline UI states and replay their navigation paths on a candidate.

Each queued path starts with the configured app-state reset. One Appium session
is reused per phase and discarded after a replay error. Safe-mode actions verify
the live control identity before interacting with it.
See docs/UI-Review-Guide.pdf and docs/BASELINE_ASSESSMENT.md before changing it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from collections import deque
from pathlib import Path
from xml.etree import ElementTree as ET

from appium import webdriver
from appium.webdriver.common.appiumby import AppiumBy

from osdiff.fsutil import private_dir, redact_data, redact_xml, write_json, write_text
from osdiff.evidence import ReplayEvidence
from osdiff import viewport
from osdiff.runner import _options, _save_verified_screenshot

DEFAULT_ANDROID_SYSTEM_PACKAGES = {
    "com.android.permissioncontroller",
    "com.google.android.permissioncontroller",
    "com.android.packageinstaller",
    "com.google.android.providers.media.module",
    "com.android.providers.media.module",
    "com.android.settings",
    "com.google.android.documentsui",
    "com.android.documentsui",
}

DEFAULT_IOS_SYSTEM_BUNDLES = {
    "com.apple.springboard",
    "com.apple.Preferences",
    "com.apple.mobileslideshow",
    "com.apple.DocumentsApp",
}

CONTROL_ATTRIBUTES = {
    "android": ("resource-id", "content-desc", "text", "class", "package"),
    "ios": ("name", "label", "value", "type"),
}
REQUIRED_DENIES = (
    r"印刷|プリント|ペアリング|接続|ファームウェア|購入|支払|削除|消去|初期化|リセット|課金|登録解除",
    r"打印|配对|连接|购买|删除|인쇄|연결|삭제|구매|imprimir|imprimer|drucken|acheter|supprimer",
    r"\b(?:(?:un|re)?pair(?:ing)?|(?:dis|re)?connect(?:ing|ion)?|bluetooth|(?:re)?print(?:er|ing)?|firmware)\b",
    r"\b(?:buy|purchase|pay(?:ment)?|subscribe|checkout|check out|upgrade|transfer|delete|erase|remove|uninstall|reset)\b",
)
_NAVIGATION = re.compile(
    r"(?:(?:open|show|view|go to) )?(?:home|settings|preferences|about(?: us)?|help(?: center)?|faq|"
    r"information|info|news|notifications?|menu|navigation|back|navigate up|close|cancel|"
    r"library|gallery|photos|images|history|profile|dashboard|search|browse|explore|favorites|"
    r"details|overview|tutorial|accessibility|appearance|privacy policy|terms(?: of service| of use| and conditions)?|"
    r"theme|language|notifications settings|account settings|other settings|others|support|"
    r"region settings|language settings|display settings|theme settings|appearance settings|app mode settings|"
    r"設定|メニュー|ヘルプ|外観|表示設定|その他|詳細|履歴|お知らせ|戻る|閉じる|"
    r"(?:open source |oss )?licen[cs]es?|legal|advanced|display|general|options|system options)"
)
_EXTRA_DENIES = (
    r"\b(?:agree|accept|allow|confirm|save|apply|add|enable|disable|send|submit|subscribe|checkout|"
    r"order|upgrade|install|sign\s*(?:in|out|up)|log\s*(?:in|out)|upload|share|sync|shutter|"
    r"camera|capture|transfer|reprint|payment|disconnect|unpair|finish|done)\b",
)
UNSUPPORTED_CONTAINERS = ("viewpager", "horizontalscrollview", "webview", "surfaceview", "textureview",
                          "xcuielementtypepageindicator")


class UnstableDestination(RuntimeError):
    """A screen changed between hierarchy and screenshot reads."""


class CrawlNavigationError(RuntimeError):
    """A verified app screen lacks an expected control or leads to another known screen."""


def _truthy(value):
    """Normalize selected XML string booleans from Android/iOS hierarchy attributes."""
    return str(value).lower() in {"1", "true", "yes"}


def _xml_root(source):
    """Parse native hierarchy XML, returning None so discovery can record a parse blocker."""
    try:
        return ET.fromstring(source)
    except Exception:
        return None


def _xpath_literal(value):
    """Encode text as an XPath literal, including values containing both quote styles."""
    value = str(value)
    if '"' not in value:
        return f'"{value}"'
    if "'" not in value:
        return f"'{value}'"
    pieces = value.split('"')
    return "concat(" + ', \'"\', '.join(f'"{p}"' for p in pieces) + ")"


def _bounds_android(value):
    """Parse positive Android bounds [x1,y1][x2,y2]; invalid/zero-sized bounds return None."""
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value or "")
    if not match:
        return None
    x1, y1, x2, y2 = map(int, match.groups())
    if x2 <= x1 or y2 <= y1:
        return None
    return {"x": x1, "y": y1, "width": x2 - x1, "height": y2 - y1}


def _bounds_ios(attrs):
    """Convert iOS position/dimensions to an integer rectangle, or return None."""
    try:
        x, y = float(attrs["x"]), float(attrs["y"])
        w, h = int(float(attrs.get("width", 0))), int(float(attrs.get("height", 0)))
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            return None
        return {"x": int(x), "y": int(y), "width": w, "height": h}
    except Exception:
        return None


def _label(platform, attrs):
    """Choose the first non-empty descriptive hierarchy attribute, not a merged control identity."""
    if platform == "android":
        values = [attrs.get("content-desc"), attrs.get("text"), attrs.get("resource-id"), attrs.get("class")]
    else:
        values = [attrs.get("name"), attrs.get("label"), attrs.get("value"), attrs.get("type")]
    return next((str(v).strip() for v in values if str(v or "").strip()), "")


def _is_input(platform, attrs):
    """Recognize native text fields; custom/web controls are outside this heuristic."""
    if platform == "android":
        return "EditText" in attrs.get("class", "") or _truthy(attrs.get("editable"))
    return attrs.get("type") in {"XCUIElementTypeTextField", "XCUIElementTypeSecureTextField"}


def _is_secure_input(platform, attrs):
    if platform == "android":
        return _truthy(attrs.get("password"))
    return attrs.get("type") == "XCUIElementTypeSecureTextField"


def _is_scrollable(platform, attrs):
    """Recognize native scroll containers; discovery currently queues only a window-wide down swipe."""
    if platform == "android":
        return _truthy(attrs.get("scrollable"))
    return attrs.get("type", "") in {
        "XCUIElementTypeScrollView", "XCUIElementTypeCollectionView",
        "XCUIElementTypeTable", "XCUIElementTypeWebView",
    }


def _is_actionable(platform, attrs):
    """Filter native controls by enabled/visible/type heuristics; this does not prove tap safety."""
    if str(attrs.get("enabled", "true")).lower() == "false":
        return False
    if platform == "android":
        return _truthy(attrs.get("clickable"))
    if str(attrs.get("visible", "true")).lower() == "false":
        return False
    return attrs.get("type", "") in {
        "XCUIElementTypeButton", "XCUIElementTypeCell", "XCUIElementTypeLink",
        "XCUIElementTypeTab", "XCUIElementTypeSwitch", "XCUIElementTypeImage",
        "XCUIElementTypeStaticText",
    }


def _locators(platform, attrs):
    """Return ordered ID/accessibility/text/class locator candidates for later replay."""
    locators = []
    if platform == "android":
        rid, desc, text, cls = (
            attrs.get("resource-id"), attrs.get("content-desc"), attrs.get("text"), attrs.get("class")
        )
        if rid:
            locators.append({"strategy": "id", "value": rid})
        if desc:
            locators.append({"strategy": "accessibility_id", "value": desc})
        if text:
            locators.append({"strategy": "xpath", "value": f"//*[@text={_xpath_literal(text)}]"})
        if cls:
            locators.append({"strategy": "class_name", "value": cls})
    else:
        name, label, typ = attrs.get("name"), attrs.get("label"), attrs.get("type")
        if name:
            locators.append({"strategy": "accessibility_id", "value": name})
        if label and label != name:
            locators.append({"strategy": "xpath", "value": f"//*[@label={_xpath_literal(label)}]"})
        if typ:
            locators.append({"strategy": "class_name", "value": typ})
    return locators


def _danger_reason(text, cfg):
    """Return the first deny-pattern reason; allowKeywords never override a deny."""
    text = str(text or "")
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text).replace("_", " ")
    for deny in (*cfg.get("denyKeywords", []), *REQUIRED_DENIES):
        if re.search(deny, text, re.I) or re.search(deny, words, re.I):
            return f"blocked_by_keyword:{deny}"
    # allowKeywords are retained only as positive metadata; they never override denies.
    return None


def _words(value):
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", value)
    return " ".join(re.sub(r"[^\w]+|_", " ", value.lower()).split())


def _navigation_label(value):
    words = _words(value).split()
    decorations = {"btn", "button", "icon", "tab", "row", "item", "link", "cell", "nav", "layout"}
    while words and words[0] in decorations:
        words.pop(0)
    while words and words[-1] in decorations:
        words.pop()
    return bool(_NAVIGATION.fullmatch(" ".join(words)))


def navigation_denial(labels, cfg):
    """Use the same non-overridable action exclusions for mapping and automatic taps."""
    return _danger_reason(" ".join(map(_words, labels)), {
        "denyKeywords": [*cfg.get("denyKeywords", []), *_EXTRA_DENIES],
    }) or _danger_reason(" ".join(labels), cfg)


def _tap_policy(node, platform, cfg):
    labels = []
    visible = []
    for child in node.iter():
        attrs = child.attrib
        role = str(attrs.get("class") or attrs.get("type") or child.tag).lower()
        if any(kind in role for kind in UNSUPPORTED_CONTAINERS):
            return "unsupported_container"
        if _truthy(attrs.get("checkable")) or any(
                kind in role for kind in ("switch", "toggle", "checkbox", "radiobutton", "slider", "seekbar")):
            return "state_changing_control"
        if platform == "android":
            labels.append(attrs.get("resource-id", "").rsplit(":id/", 1)[-1])
            keys = ("content-desc", "text")
        else:
            labels.extend([attrs.get("name", ""), attrs.get("value", "")])
            keys = ("label",)
        visible.extend(attrs[key] for key in keys if attrs.get(key))
    reason = navigation_denial(labels + visible, cfg)
    if reason:
        return reason
    evidence = visible or [value for value in labels if value]
    if not evidence or not all(_navigation_label(value) for value in evidence):
        return "navigation_intent_unverified"
    return None


def _control_identity(platform, attrs, *, input_field=False):
    """Hash native identity attributes without adding raw values to traces."""
    ignored = {"text", "value"} if input_field else set()
    if platform == "android":
        # UiAutomator2 reports these missing attributes as "null" in live lookups and omits them in XML.
        attrs = dict(attrs)
        for key in ("resource-id", "content-desc"):
            if attrs.get(key) == "null":
                attrs[key] = ""
    values = tuple(
        str(attrs.get(key) or "").strip()
        for key in CONTROL_ATTRIBUTES[platform] if key not in ignored
    )
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _control_danger(platform, attrs, cfg):
    if platform == "android":
        resource = str(attrs.get("resource-id") or "").rsplit(":id/", 1)[-1]
        descriptors = (resource, attrs.get("content-desc"), attrs.get("text"))
    else:
        descriptors = (attrs.get("name"), attrs.get("label"), attrs.get("value"))
    return _danger_reason(" ".join(str(value) for value in descriptors if value), cfg)


def _normalize_for_fingerprint(source, cfg):
    """Serialize configured hierarchy attributes in tree order with dynamic-value normalization."""
    root = _xml_root(source)
    if root is None:
        return re.sub(r"\s+", " ", source or "").strip()

    attributes = cfg.get(
        "fingerprintAttributes",
        ["type", "class", "name", "label", "text", "value", "resource-id", "content-desc", "enabled", "clickable", "scrollable"],
    )
    attributes = dict.fromkeys([*attributes, "checked", "selected", "checkable", "expanded", "visible", "displayed"])
    ignore_patterns = [re.compile(p) for p in cfg.get("fingerprintIgnorePatterns", [])]
    rows = []

    def normalized(value):
        value = str(value)
        for pattern in ignore_patterns:
            value = pattern.sub("<dynamic>", value)
        return value

    def walk(node, depth=0):
        values = []
        for key in attributes:
            value = node.attrib.get(key)
            if key == "class" and value == "TextView":
                value = "Text"
            if value not in (None, ""):
                values.append(f"{key}={normalized(value)}")
        if values:
            rows.append(f"{depth}:{node.tag}:" + "|".join(values))
        for child in list(node):
            walk(child, depth + 1)

    walk(root)
    return "\n".join(rows)


def state_fingerprint(source, cfg, context=None):
    """Hash normalized UI plus supplied foreground context into a 16-character state key.
    
    Device process IDs can change on every relaunch and are excluded."""
    normalized = _normalize_for_fingerprint(source, cfg)
    foreground = {key: value for key, value in (context or {}).items() if key != "pid" and value}
    if foreground:
        normalized += "\n@context:" + "|".join(f"{key}={foreground[key]}" for key in sorted(foreground))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _screen_markers(source, platform, cfg):
    """Hash stable native screen labels and IDs without retaining screen text."""
    root = _xml_root(source)
    markers = set()
    if root is None:
        return markers
    patterns = [re.compile(pattern) for pattern in cfg.get("fingerprintIgnorePatterns", [])]
    keys = ("resource-id", "content-desc", "text") if platform == "android" else ("name", "label")
    for node in root.iter():
        if _is_input(platform, node.attrib):
            continue
        values = [str(node.get(key) or "").strip() for key in keys]
        if not any(values):
            continue
        marker = "\0".join(values)
        for pattern in patterns:
            marker = pattern.sub("<dynamic>", marker)
        markers.add(hashlib.sha256(marker.encode()).hexdigest())
    return markers


def discover_actions(source, platform, cfg):
    """Collect control identities and locator candidates for live verification."""
    root = _xml_root(source)
    if root is None:
        return [], [{"label": "(hierarchy)", "reason": "hierarchy_parse_failed"}], []

    actions, blocked, input_nodes = [], [], []
    seen = {}
    has_scrollable = False
    excluded = set()
    for node in root.iter():
        if node in excluded:
            continue
        attrs = node.attrib
        control_type = (attrs.get("class") or attrs.get("type") or node.tag).lower()
        if any(kind in control_type for kind in UNSUPPORTED_CONTAINERS):
            blocked.append({"label": "(container)", "reason": "unsupported_container"})
        elif _is_scrollable(platform, attrs) and control_type not in {"android.widget.scrollview", "android.widget.listview",
                                                                       "xcuielementtypetable"}:
            blocked.append({"label": "(scroll container)", "reason": "scroll_direction_unverified"})
        if cfg.get("safeMode", True) and any(kind in control_type for kind in UNSUPPORTED_CONTAINERS):
            excluded.update(node.iter())
            continue
        if cfg.get("safeMode", True) and _is_actionable(platform, attrs) and not _is_input(platform, attrs):
            reason = _tap_policy(node, platform, cfg)
            if reason:
                excluded.update(node.iter())
                blocked.append({"label": _label(platform, attrs) or "(unnamed)", "reason": reason})
                continue
        bounds = _bounds_android(attrs.get("bounds")) if platform == "android" else _bounds_ios(attrs)
        if _is_input(platform, attrs):
            input_attrs = {key: value for key, value in attrs.items() if key not in {"text", "value"}}
            label = _label(platform, input_attrs)
            input_nodes.append({
                "label": label,
                "locators": _locators(platform, input_attrs),
                "controlIdentity": _control_identity(platform, input_attrs, input_field=True),
                "bounds": bounds,
                "secure": _is_secure_input(platform, attrs),
                "matchingLabel": label.rsplit(":id/", 1)[-1],
            })
            if cfg.get("safeMode", True):
                continue
        if _is_scrollable(platform, attrs):
            has_scrollable = True
        if not _is_actionable(platform, attrs):
            continue
        if not bounds:
            blocked.append({"label": "(control)", "reason": "invalid_bounds"})
            continue

        label = _label(platform, attrs)
        locators = _locators(platform, attrs)
        if not locators or (cfg.get("safeMode", True) and all(item["strategy"] == "class_name" for item in locators)):
            blocked.append({"label": "(unidentified control)", "reason": "no_stable_locator"})
            continue

        primary = locators[0]
        dedupe_base = f"{primary.get('strategy')}|{primary.get('value')}"
        ordinal = seen.get(dedupe_base, 0)
        seen[dedupe_base] = ordinal + 1
        actions.append({
            "kind": "tap", "label": label or "(unnamed)", "locators": locators,
            "ordinal": ordinal, "bounds": bounds, "controlIdentity": _control_identity(platform, attrs),
            "subtreeIdentity": state_fingerprint(ET.tostring(node, encoding="unicode"), {}),
        })

    if has_scrollable:
        if cfg.get("enableScrolling", True):
            actions.append({"kind": "scroll_down", "label": "Scroll down"})
        else:
            blocked.append({"label": "(scroll container)", "reason": "scrolling_disabled"})
    if not actions and not blocked and not input_nodes:
        if not any(node.get(key) for node in root.iter() for key in ("text", "label", "content-desc", "value")):
            blocked.append({"label": "(screen)", "reason": "no_observable_controls"})

    actions.sort(key=lambda a: (
        a.get("kind") == "scroll_down",
        0 if any(l.get("strategy") in ("id", "accessibility_id") for l in a.get("locators", [])) else 1,
        a.get("label", ""),
    ))
    max_actions = int(cfg.get("maxActionsPerScreen", 24))
    if len(actions) > max_actions:
        blocked.append({
            "label": "(action limit)", "reason": "actions_truncated",
            "totalActions": len(actions), "exploredActions": max_actions,
        })
    return actions[:max_actions], blocked, input_nodes


def _find_elements(driver, locator, *, strict=False):
    """Query a locator and optionally preserve transport errors."""
    mapping = {
        "id": AppiumBy.ID, "accessibility_id": AppiumBy.ACCESSIBILITY_ID,
        "xpath": AppiumBy.XPATH, "class_name": AppiumBy.CLASS_NAME,
    }
    by = mapping.get(locator["strategy"])
    if by is None:
        return []
    try:
        return driver.find_elements(by, locator["value"])
    except Exception:
        if strict:
            raise
        return []


def _find_for_action(driver, action):
    """Resolve a locator by its ordinal when unsafe mode is explicitly selected."""
    ordinal = int(action.get("ordinal", 0))
    for locator in action.get("locators", []):
        matches = _find_elements(driver, locator)
        if ordinal < len(matches):
            return matches[ordinal]
    return None


def _verified_control(driver, platform, action, cfg, *, input_field=False):
    """Resolve one live control with the recorded identity and a safe, actionable state."""
    expected = action.get("controlIdentity")
    if not expected:
        return None
    queried, any_matches = False, False
    for locator in action["locators"]:
        if locator["strategy"] == "class_name":
            continue
        elements = _find_elements(driver, locator, strict=True)
        queried, any_matches = True, any_matches or bool(elements)
        matches = []
        for element in elements:
            attrs = {key: element.get_attribute(key) for key in CONTROL_ATTRIBUTES[platform]}
            if _control_identity(platform, attrs, input_field=input_field) == expected:
                matches.append((element, attrs))
        if len(matches) > 1:
            return None
        if len(matches) == 1:
            element, attrs = matches[0]
            if not input_field and platform == "android" and not _truthy(element.get_attribute("clickable")):
                return None
            if (not element.is_enabled() or not element.is_displayed()
                    or _control_danger(platform, attrs, cfg)):
                return None
            return element
    if not input_field and queried and not any_matches:
        raise CrawlNavigationError("Expected control is absent on the app screen")
    return None


def _tap(driver, platform, action, cfg):
    """Click a verified safe-mode control once, or use legacy targeting in unsafe mode."""
    if cfg.get("safeMode", True):
        element = _verified_control(driver, platform, action, cfg)
        if element is None:
            raise RuntimeError("Could not verify a unique, safe live control")
        # Refresh the complete hierarchy after resolving the live element.
        source = driver.page_source
        if not isinstance(source, str):
            raise RuntimeError("Could not read the control hierarchy")
        candidates, _, _ = discover_actions(source, platform, cfg)
        matches = [item for item in candidates if item.get("controlIdentity") == action["controlIdentity"]]
        if len(matches) != 1 or matches[0]["subtreeIdentity"] != action.get("subtreeIdentity"):
            raise RuntimeError("Control or its safety context changed before tapping")
        element.click()
        return

    element = _find_for_action(driver, action)
    if element is not None:
        try:
            element.click()
            return
        except Exception:
            try:
                if platform == "android":
                    driver.execute_script("mobile: clickGesture", {"elementId": element.id})
                else:
                    driver.execute_script("mobile: tap", {"elementId": element.id, "x": 1, "y": 1})
                return
            except Exception:
                pass

    # Coordinate fallback is allowed only for controls that had no stable locator.
    if action.get("locators"):
        raise RuntimeError(f"Expected control occurrence not found: {action.get('label')}")
    bounds = action.get("bounds") or {}
    x = int(bounds.get("x", 0) + bounds.get("width", 0) / 2)
    y = int(bounds.get("y", 0) + bounds.get("height", 0) / 2)
    if x <= 0 or y <= 0:
        raise RuntimeError(f"Unable to locate action: {action.get('label')}")
    if platform == "android":
        driver.execute_script("mobile: clickGesture", {"x": x, "y": y})
    else:
        driver.execute_script("mobile: tap", {"x": x, "y": y})


def _scroll(driver, platform):
    """Swipe downward through the visible window; no container or scroll-end evidence is returned."""
    size = driver.get_window_size()
    x = int(size["width"] * 0.5)
    driver.swipe(x, int(size["height"] * 0.78), x, int(size["height"] * 0.25), 450)


def execute_action(driver, platform, action, settle_seconds=0.5, *, cfg=None):
    """Execute a tap/down-scroll and sleep for stabilization; foreground checking belongs to replay."""
    if action["kind"] == "tap":
        _tap(driver, platform, action, cfg or {})
    elif action["kind"] == "scroll_down":
        _scroll(driver, platform)
    else:
        raise RuntimeError(f"Unsupported crawler action: {action['kind']}")
    time.sleep(settle_seconds)


def _input_value(rule):
    """Resolve an input rule from its environment variable, falling back to an inline value."""
    if rule.get("env"):
        value = os.getenv(rule["env"])
        if value is not None:
            return value
    return rule.get("value")


def fill_known_inputs(driver, platform, source, cfg, *, confirm=None):
    """Fill recognized fields and return metadata plus blocked reasons without storing input values.
    
    Safe mode verifies the live field identity before entering test data."""
    _, _, inputs = discover_actions(source, platform, cfg)
    rules = cfg.get("autoInputRules", [])
    filled, blocked = [], []
    for field in inputs:
        haystack = field.get("label", "")
        label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", field["matchingLabel"]).replace("_", " ")
        rule = next((r for r in rules if re.search(r.get("pattern", "$^"), label, re.I)), None)
        if not rule:
            blocked.append({"label": haystack or "(input)", "reason": "no_auto_input_rule"})
            continue
        value = _input_value(rule)
        if value in (None, ""):
            blocked.append({"label": haystack or "(input)", "reason": f"missing_input_value:{rule.get('env','inline')}"})
            continue
        rule_label = f"{rule.get('env', '')} {rule.get('pattern', '')}".replace("_", " ").replace(r"\b", " ")
        require_secure = rule.get("secure") is True or bool(re.search(r"password|passcode|\bpin\b", rule_label, re.I))
        if require_secure and not field["secure"]:
            blocked.append({"label": haystack, "reason": "secure_input_required"})
            continue
        try:
            if confirm:
                confirm()
            element = (_verified_control(driver, platform, field, cfg, input_field=True)
                       if cfg.get("safeMode", True) else _find_for_action(driver, field))
            if element is None:
                blocked.append({"label": haystack or "(input)", "reason": "input_not_verified"})
                continue
            if require_secure:
                attribute = "password" if platform == "android" else "type"
                if not _is_secure_input(platform, {attribute: element.get_attribute(attribute)}):
                    blocked.append({"label": haystack, "reason": "secure_input_not_verified"})
                    continue
            element.clear()
            element.send_keys(str(value))
            filled.append({"label": haystack or "(input)", "source": rule.get("env", "inline")})
        except Exception as exc:
            blocked.append({"label": haystack or "(input)", "reason": f"input_failed:{type(exc).__name__}"})
    return filled, blocked


def _sensitive_values(cfg):
    """Collect configured secrets and environment-backed input values for literal redaction."""
    values = list(cfg.get("sensitiveValues", []))
    for rule in cfg.get("autoInputRules", []):
        values.extend((_input_value(rule), rule.get("value")))
    return [v for v in values if v]


def _redact_source(source, cfg):
    return redact_xml(source, _sensitive_values(cfg))


def _save_checkpoint(driver, platform, checkpoint, state_id, path_actions, out_root, cfg,
                     metadata=None, recent_actions=None, *, source=None, confirm=None, device_id=None):
    """Persist verified screenshot, hierarchy and trace evidence."""
    folder = private_dir(Path(out_root) / "auto_crawl" / checkpoint)
    screenshot = folder / "screen.png"
    if source is None:
        source = driver.page_source or ""
    redacted_source = _redact_source(source, cfg)
    for attempt in range(2):
        try:
            if confirm:
                confirm()
            _save_verified_screenshot(driver, screenshot, cfg.get("sensitiveRegions", {}).get(platform, []), confirm=confirm)
            break
        except UnstableDestination:
            if attempt:
                raise
            time.sleep(float(cfg.get("settleSeconds", .6)))
    write_text(folder / "source.xml", redacted_source)
    secrets = _sensitive_values(cfg)
    state = {
        "scenario": "auto_crawl", "checkpoint": checkpoint, "platform": platform,
        "systemInsets": viewport.capture(driver, platform, device_id, screenshot),
        "crawler": True, "stateFingerprint": state_id, "path": redact_data(path_actions, secrets),
        "assertions": [], "recentActions": redact_data(recent_actions or [], secrets),
        "windowSize": driver.get_window_size(), "capturedEpoch": time.time(),
        "metadata": redact_data(metadata or {}, secrets),
    }
    write_json(folder / "state.json", state)
    return source


def _new_driver(server_url, runtime, platform):
    """Create a target-specific Appium session using runner's shared capability construction."""
    return webdriver.Remote(server_url, options=_options(runtime, platform))


def _foreground_context(driver, platform):
    """Read Android package/activity or iOS bundle/pid, returning unknown fields on probe failure."""
    if platform == "android":
        package = None
        activity = None
        try:
            package = driver.current_package
        except Exception:
            pass
        try:
            activity = driver.current_activity
        except Exception:
            pass
        return {"package": package, "activity": activity}
    try:
        info = driver.execute_script("mobile: activeAppInfo", {}) or {}
    except Exception:
        info = {}
    return {"bundleId": info.get("bundleId"), "pid": info.get("pid")}


def _assert_allowed_foreground(driver, platform, runtime, cfg):
    """Require the target app in safe mode and honor external allowances in unsafe mode."""
    context = _foreground_context(driver, platform)
    if platform == "android":
        expected = runtime.get("appPackage")
        current = context.get("package")
        allowed = set(DEFAULT_ANDROID_SYSTEM_PACKAGES)
        allowed.update(cfg.get("allowedSystemPackages", {}).get("android", []))
    else:
        expected = runtime.get("bundleId")
        current = context.get("bundleId")
        allowed = set(DEFAULT_IOS_SYSTEM_BUNDLES)
        allowed.update(cfg.get("allowedSystemPackages", {}).get("ios", []))
    if not current:
        raise RuntimeError("Unable to determine the foreground application")
    if current == expected:
        return context
    if not cfg.get("safeMode", True) and current in allowed:
        return context
    raise RuntimeError(f"Navigation left target app: active={current!r}, expected={expected!r}")


def _app_source(driver, platform, context, cfg):
    source = driver.page_source or ""
    if not cfg.get("safeMode", True):
        return source
    root = _xml_root(source)
    if root is None:
        raise RuntimeError("Native app hierarchy could not be read")
    if platform == "ios":
        overlay = (any(node.get("type", node.tag) == "XCUIElementTypeAlert" for node in root.iter())
                   or sum(node.get("type", node.tag) == "XCUIElementTypeApplication" for node in root.iter()) > 1)
    else:
        external = DEFAULT_ANDROID_SYSTEM_PACKAGES - {context.get("package")}
        overlay = any(node.get("package") in external or node.get("package") not in (None, "", context.get("package"))
                      or node.get("resource-id") == "android:id/alertTitle" for node in root.iter())
    if overlay:
        raise RuntimeError("A system surface or alert needs operator input")
    return source


def _run_reset_command(command, runtime, timeout):
    """Expand udid/appId placeholders and run an operator-owned argument array without a shell.
    
    A zero exit code is trusted as reset evidence; app/binary preservation is an
    operator contract, not independently verified by this helper."""
    if not isinstance(command, list) or not command:
        raise RuntimeError("resetCommand must be a non-empty JSON array")
    mapping = {
        "udid": runtime.get("udid", ""),
        "appId": runtime.get("appPackage") or runtime.get("bundleId") or "",
    }
    expanded = [str(part).format(**mapping) for part in command]
    subprocess.run(expanded, check=True, text=True, capture_output=True, timeout=timeout)


def _prepare_path(driver, runtime, platform, cfg):
    """Terminate, reset according to strategy, activate, and verify foreground; return reset determinism.
    
    Android pm clear preserves the binary but clears data/permissions. Simulator
    reinstallation belongs only to virtual testing. Real iOS relaunch returns False.
    Reset commands are trusted; explicit mode authorization is still incomplete."""
    app_id = runtime.get("appPackage") if platform == "android" else runtime.get("bundleId")
    if not app_id:
        capabilities = driver.capabilities or {}
        key = "appPackage" if platform == "android" else "bundleId"
        app_id = capabilities.get(f"appium:{key}") or capabilities.get(key)
        if app_id:
            runtime[key] = app_id
    if not app_id:
        raise RuntimeError("Unable to determine target app package/bundle ID for automatic crawling")
    try:
        driver.terminate_app(app_id)
    except Exception:
        pass

    strategy = runtime.get("resetStrategy") or cfg.get("resetStrategy") or "relaunch"
    timeout = int(cfg.get("resetTimeoutSeconds", 45))
    deterministic = False
    if strategy == "android_clear_data":
        if platform != "android":
            raise RuntimeError("android_clear_data reset strategy is Android-only")
        adb = runtime.get("adbPath") or shutil.which("adb")
        if not adb:
            raise RuntimeError("adb is required for android_clear_data reset strategy")
        proc = subprocess.run(
            [adb, "-s", runtime["udid"], "shell", "pm", "clear", app_id],
            text=True, capture_output=True, timeout=timeout,
        )
        if proc.returncode != 0 or "Success" not in (proc.stdout or ""):
            raise RuntimeError(f"Unable to clear target app data: {(proc.stderr or proc.stdout).strip()}")
        deterministic = True
    elif strategy == "ios_simulator_reinstall":
        if platform != "ios" or runtime.get("preinstalled") or not runtime.get("appPath"):
            raise RuntimeError("ios_simulator_reinstall requires a virtual iOS build")
        xcrun = shutil.which("xcrun")
        if not xcrun:
            raise RuntimeError("xcrun is required for iOS simulator reset")
        removed = subprocess.run([xcrun, "simctl", "uninstall", runtime["udid"], app_id],
                                 text=True, capture_output=True, timeout=timeout)
        if removed.returncode:
            raise RuntimeError("Simulator uninstall failed. Clean application data could not be verified.")
        proc = subprocess.run([xcrun, "simctl", "install", runtime["udid"], runtime["appPath"]], text=True, capture_output=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"Unable to reinstall simulator app: {(proc.stderr or proc.stdout).strip()}")
        deterministic = True
    elif strategy == "reset_command":
        _run_reset_command(runtime.get("resetCommand"), runtime, timeout)
        deterministic = True
    elif strategy == "relaunch":
        deterministic = False
    elif strategy == "driver":
        # Intended for fresh emulator/simulator sessions. Within a reused session it is
        # not guaranteed to reset application data, so do not claim deterministic isolation.
        deterministic = False
    else:
        raise RuntimeError(f"Unsupported resetStrategy: {strategy}")

    try:
        activated = driver.activate_app(app_id)
        if activated is False:
            raise RuntimeError("activate_app returned false")
    except Exception as exc:
        raise RuntimeError(f"Unable to activate target app {app_id}: {exc}") from exc
    time.sleep(float(cfg.get("settleSeconds", 0.6)))
    _assert_allowed_foreground(driver, platform, runtime, cfg)
    return deterministic


def replay_path(server_url, runtime, platform, path_actions, cfg, driver=None):
    """Return (driver, action trace, error, deterministic reset) after replay from launch.
    
    A caller-supplied driver remains caller-owned on failure. If this function
    created the driver, it quits on replay failure and transfers ownership on success.
    Session creation errors occur before the replay try block."""
    owns_driver = driver is None
    if driver is None:
        driver = _new_driver(server_url, runtime, platform)
    trace = []
    try:
        deterministic = _prepare_path(driver, runtime, platform, cfg)
        settle = float(cfg.get("settleSeconds", 0.6))

        def confirm():
            return _assert_allowed_foreground(driver, platform, runtime, cfg)

        for index, action in enumerate(path_actions):
            source = _app_source(driver, platform, confirm(), cfg)
            filled, blocked_inputs = fill_known_inputs(driver, platform, source, cfg, confirm=confirm)
            started = time.monotonic()
            rec = {
                "index": index, "action": action, "status": "running",
                "durationSeconds": 0.0, "inputsFilled": filled, "blockedInputs": blocked_inputs,
            }
            try:
                confirm()
                execute_action(driver, platform, action, 0, cfg=cfg)
                rec["durationSeconds"] = round(time.monotonic() - started, 3)
                rec["settleSeconds"] = settle
                time.sleep(settle)
                confirm()
                rec["status"] = "passed"
            except Exception as exc:
                rec["status"] = "failed"
                if isinstance(exc, CrawlNavigationError):
                    rec["failureKind"] = "navigation"
                rec["error"] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                if "settleSeconds" not in rec:
                    rec["durationSeconds"] = round(time.monotonic() - started, 3)
                trace.append(rec)
        return driver, trace, None, deterministic
    except Exception as exc:
        if owns_driver:
            try:
                driver.quit()
            except Exception:
                pass
        return None, trace, f"{type(exc).__name__}: {exc}", False


def _close_driver(driver):
    """Best-effort Appium quit; callers own deciding when a failed session must be replaced."""
    if driver:
        try:
            driver.quit()
        except Exception:
            pass


def _read_destination(driver, platform, runtime, cfg):
    def confirm():
        return _assert_allowed_foreground(driver, platform, runtime, cfg)

    source = _app_source(driver, platform, confirm(), cfg)
    filled, blocked_inputs = fill_known_inputs(driver, platform, source, cfg, confirm=confirm)
    if filled:
        time.sleep(float(cfg.get("afterInputSettleSeconds", 0.3)))
        source = _app_source(driver, platform, confirm(), cfg)
    context = confirm()
    expected = state_fingerprint(source, cfg, context)

    def verify_capture():
        active = confirm()
        fresh = _app_source(driver, platform, active, cfg)
        if state_fingerprint(fresh, cfg, active) != expected:
            raise UnstableDestination("Destination changed during capture")
        return active

    return source, context, filled, blocked_inputs, verify_capture


def crawl_baseline(server_url, runtime, platform, out_root, cfg):
    """Breadth-first traversal of reset-to-launch action paths with checkpoint/graph persistence.
    
    Retain every path for replay but expand each state only once. Blocked, failed, and
    truncated branches and exhausted limits force PARTIAL."""
    cfg = {**cfg, "sensitiveValues": [*cfg.get("sensitiveValues", []), runtime.get("udid")]}
    max_screens = int(cfg.get("maxScreens", 120))
    max_depth = int(cfg.get("maxDepth", 12))
    max_total_paths = int(cfg.get("maxTotalPaths", 800))
    settle = float(cfg.get("settleSeconds", 0.6))

    queue = deque([[]])
    visited = {}
    graph = {
        "platform": platform, "mode": "auto_crawl", "screens": [], "edges": [],
        "blockedActions": [], "blockedInputs": [], "replayFailures": [],
        "limits": {"maxScreens": max_screens, "maxDepth": max_depth, "maxTotalPaths": max_total_paths},
        "limitReached": False, "depthFrontierReached": False,
        "actionsTruncated": 0, "deterministicReset": True,
    }

    attempted_paths = 0
    driver = None
    try:
        while queue and len(visited) < max_screens and attempted_paths < max_total_paths:
            path_actions = queue.popleft()
            attempted_paths += 1
            trace = []
            try:
                if driver is None:
                    driver = _new_driver(server_url, runtime, platform)
                used_driver, trace, replay_error, deterministic = replay_path(
                    server_url, runtime, platform, path_actions, cfg, driver=driver
                )
                graph["deterministicReset"] = graph["deterministicReset"] and deterministic
                graph["blockedInputs"].extend(
                    {"pathAttempt": attempted_paths, "step": action["index"], **item}
                    for action in trace for item in action.get("blockedInputs", [])
                )
                if used_driver is None:
                    raise RuntimeError(replay_error)
                driver = used_driver
                time.sleep(settle)
                source, context, filled, blocked_inputs, confirm = _read_destination(driver, platform, runtime, cfg)
                state_id = state_fingerprint(source, cfg, context)
                graph["blockedInputs"].extend({"pathAttempt": attempted_paths, **item} for item in blocked_inputs)
                revisited = state_id in visited
                checkpoint = f"screen_{len(graph['screens'])+1:04d}_{state_id[:8]}"
                actions, blocked, _ = discover_actions(source, platform, cfg)
                markers = sorted(_screen_markers(source, platform, cfg))
                _save_checkpoint(
                    driver, platform, checkpoint, state_id, path_actions, out_root, cfg,
                    metadata={
                        "depth": len(path_actions), "actionsDiscovered": len(actions),
                        "inputsFilled": filled, "blockedInputs": blocked_inputs,
                        "foreground": context,
                    },
                    recent_actions=trace, source=source, confirm=confirm, device_id=runtime.get("udid"),
                )
            except Exception as exc:
                graph["replayFailures"].append({"path": path_actions, "error": f"{type(exc).__name__}: {exc}", "trace": trace})
                _close_driver(driver)
                driver = None
                continue
            visited.setdefault(state_id, checkpoint)
            graph["actionsTruncated"] += sum(1 for item in blocked if item.get("reason") == "actions_truncated")
            graph["screens"].append({
                "checkpoint": checkpoint, "stateFingerprint": state_id, "depth": len(path_actions),
                "path": path_actions, "actionsDiscovered": len(actions),
                "actionLabels": [a.get("label") for a in actions],
                "markers": markers, "context": {k: v for k, v in context.items() if k != "pid"},
            })
            graph["blockedActions"].extend({"checkpoint": checkpoint, **item} for item in blocked)

            if revisited:
                graph["screens"][-1]["revisits"] = visited[state_id]
                if path_actions and path_actions[-1]["kind"] == "scroll_down":
                    # A window swipe with no new state may have missed the container.
                    graph["blockedActions"].append({"checkpoint": checkpoint, "reason": "scroll_end_unverified"})
                continue
            if len(path_actions) >= max_depth:
                if actions:
                    graph["depthFrontierReached"] = True
                continue
            for action in actions:
                child_path = path_actions + [action]
                queue.append(child_path)
                graph["edges"].append({"from": checkpoint, "action": action, "depth": len(child_path)})
    finally:
        _close_driver(driver)

    if queue or len(visited) >= max_screens or attempted_paths >= max_total_paths:
        graph["limitReached"] = True
    graph["attemptedPaths"] = attempted_paths
    graph["distinctStates"] = len(visited)
    graph["discoveredScreens"] = len(graph["screens"])
    graph["queueRemaining"] = len(queue)
    graph["baselineReplayFailures"] = len(graph["replayFailures"])
    incomplete = any([
        graph["limitReached"], graph["depthFrontierReached"], graph["blockedInputs"],
        graph["blockedActions"], graph["replayFailures"],
        not graph["deterministicReset"], not visited,
    ])
    graph["coverageStatus"] = "PARTIAL" if incomplete else "COMPLETE_WITHIN_POLICY"
    graph["resetIsolationStatus"] = "DETERMINISTIC" if graph["deterministicReset"] else "NON_DETERMINISTIC"
    graph["coverageNote"] = (
        "Coverage means all UI states reachable from launch under the current crawler policy, credentials/test data, "
        "reset strategy and configured limits. Replay failures, blocked/truncated actions, missing inputs, or a non-"
        "deterministic reset strategy force PARTIAL coverage."
    )

    out_root = private_dir(out_root)
    write_json(out_root / "auto-crawl-graph.json", redact_data(graph, _sensitive_values(cfg)))
    summary = [{
        "scenario": "auto_crawl", "platform": platform,
        "status": "passed" if graph["discoveredScreens"] > 0 else "failed",
        "error": None if graph["discoveredScreens"] > 0 else "No screens discovered",
        "actions": [],
        "checkpointsCaptured": [screen["checkpoint"] for screen in graph["screens"]],
        "checkpointsExpected": [screen["checkpoint"] for screen in graph["screens"]],
        "crawler": {
            "discoveredScreens": graph["discoveredScreens"], "coverageStatus": graph["coverageStatus"],
            "baselineReplayFailures": graph["baselineReplayFailures"], "resetIsolationStatus": graph["resetIsolationStatus"],
        },
    }]
    write_json(out_root / "run-summary.json", summary)
    return graph


def replay_candidate_graph(server_url, runtime, platform, baseline_graph, out_root, cfg):
    """Replay baseline paths and retain candidate reset, capture, and input evidence."""
    cfg = {**cfg, "sensitiveValues": [*cfg.get("sensitiveValues", []), runtime.get("udid")]}
    reproduced, failures, input_blockers = 0, [], []
    captured = []
    screens = baseline_graph.get("screens", [])
    known_fingerprints = {screen.get("stateFingerprint") for screen in screens}
    driver = None
    deterministic_all = True
    try:
        for screen in screens:
            checkpoint = screen["checkpoint"]
            path_actions = screen.get("path", [])
            trace = []
            try:
                if driver is None:
                    driver = _new_driver(server_url, runtime, platform)
                used_driver, trace, error, deterministic = replay_path(
                    server_url, runtime, platform, path_actions, cfg, driver=driver
                )
                deterministic_all = deterministic_all and deterministic
                input_blockers.extend(
                    {"checkpoint": checkpoint, "step": action["index"], **item}
                    for action in trace for item in action.get("blockedInputs", [])
                )
                if used_driver is None:
                    raise RuntimeError(error)
                driver = used_driver
                time.sleep(float(cfg.get("settleSeconds", 0.6)))
                source, context, filled, blocked_inputs, confirm = _read_destination(driver, platform, runtime, cfg)
                input_blockers.extend({"checkpoint": checkpoint, **item} for item in blocked_inputs)
                state_id = state_fingerprint(source, cfg, context)
                verified = state_id == screen.get("stateFingerprint")
                _save_checkpoint(
                    driver, platform, checkpoint, state_id, path_actions, out_root, cfg,
                    metadata={
                        "replayedFromBaseline": True,
                        "baselineStateFingerprint": screen.get("stateFingerprint"),
                        "destinationVerified": verified,
                        "inputsFilled": filled, "blockedInputs": blocked_inputs,
                        "foreground": context,
                    },
                    recent_actions=trace, source=source, confirm=confirm, device_id=runtime.get("udid"),
                )
                captured.append(checkpoint)
                if not verified:
                    if state_id in known_fingerprints:
                        raise CrawlNavigationError("Candidate reached a different known baseline screen")
                    raise RuntimeError("Candidate destination could not be verified")
                reproduced += 1
            except Exception as exc:
                navigation = isinstance(exc, CrawlNavigationError) or bool(
                    trace and trace[-1].get("failureKind") == "navigation"
                )
                failures.append({"checkpoint": checkpoint, "error": f"{type(exc).__name__}: {exc}",
                                 "path": path_actions, "trace": trace,
                                 "kind": "navigation" if navigation else "evidence"})
                _close_driver(driver)
                driver = None
    finally:
        _close_driver(driver)

    result = {
        "platform": platform, "mode": "candidate_replay",
        "baselineScreens": len(screens),
        "reproducedScreens": reproduced, "failedPaths": failures,
        "deterministicReset": bool(captured) and deterministic_all, "blockedInputs": input_blockers,
    }
    out_root = private_dir(out_root)
    write_json(out_root / "auto-crawl-replay.json", redact_data(result, _sensitive_values(cfg)))
    summary = [{
        "scenario": "auto_crawl", "platform": platform,
        "status": "passed" if screens else "failed",
        "error": None if screens else "Baseline graph has no screens",
        "actions": [],
        "checkpointsCaptured": captured,
        "checkpointsExpected": [screen["checkpoint"] for screen in screens],
        "checkpointFailures": {
            failure["checkpoint"]: redact_data(
                {key: failure[key] for key in ("error", "trace")}, _sensitive_values(cfg)
            ) | {"kind": failure["kind"]}
            for failure in failures
        },
        "crawler": {
            "baselineScreens": len(screens),
            "reproducedScreens": reproduced, "failedPaths": len(failures),
        },
    }]
    write_json(out_root / "run-summary.json", summary)
    return result


def coverage_summary(baseline_graph, candidate_replay: ReplayEvidence):
    """Require complete discovery, replay, and verified reset isolation on both targets."""
    baseline_count = int(baseline_graph.get("discoveredScreens", 0))
    candidate_count = int(candidate_replay.get("reproducedScreens", 0))
    candidate_failures = len(candidate_replay.get("failedPaths", []))
    baseline_reset = baseline_graph.get("resetIsolationStatus", "UNKNOWN")
    if baseline_graph.get("deterministicReset") is False:
        baseline_reset = "NON_DETERMINISTIC"
    candidate_reset = {
        True: "DETERMINISTIC", False: "NON_DETERMINISTIC",
    }.get(candidate_replay.get("deterministicReset"), "UNKNOWN")
    reset_statuses = {baseline_reset, candidate_reset}
    reset_status = ("NON_DETERMINISTIC" if "NON_DETERMINISTIC" in reset_statuses
                    else "DETERMINISTIC" if reset_statuses == {"DETERMINISTIC"} else "UNKNOWN")
    candidate_blockers = len(candidate_replay.get("blockedInputs", []))
    baseline_incomplete = any(baseline_graph.get(key) for key in (
        "blockedInputs", "blockedActions", "replayFailures", "actionsTruncated",
        "depthFrontierReached", "limitReached", "queueRemaining",
    ))
    complete = (
        baseline_graph.get("coverageStatus") == "COMPLETE_WITHIN_POLICY"
        and baseline_count > 0 and candidate_count == baseline_count
        and baseline_graph.get("attemptedPaths", baseline_count) == baseline_count
        and not baseline_incomplete and not candidate_failures and not candidate_blockers
        and reset_status == "DETERMINISTIC"
    )
    return {
        "mode": "automatic",
        "discoveredBaselineScreens": baseline_count,
        "candidateScreensReproduced": candidate_count,
        "candidatePathFailures": candidate_failures,
        "baselineReplayFailures": len(baseline_graph.get("replayFailures", [])),
        "blockedUnsafeActions": len(baseline_graph.get("blockedActions", [])),
        "blockedInputs": len(baseline_graph.get("blockedInputs", [])),
        "actionsTruncated": int(baseline_graph.get("actionsTruncated", 0)),
        "candidateBlockedInputs": candidate_blockers,
        "coverageStatus": "COMPLETE_WITHIN_POLICY" if complete else "PARTIAL",
        "resetIsolationStatus": reset_status,
        "baselineResetIsolationStatus": baseline_reset,
        "candidateResetIsolationStatus": candidate_reset,
        "depthFrontierReached": bool(baseline_graph.get("depthFrontierReached")),
        "limitReached": bool(baseline_graph.get("limitReached")),
        "coverageNote": baseline_graph.get("coverageNote"),
    }
