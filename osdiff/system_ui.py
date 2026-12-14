"""Guard explicit scenario interactions with declared OS-owned or camera UI."""

import math
import re

from selenium.common.exceptions import NoAlertPresentException, StaleElementReferenceException, TimeoutException
from selenium.webdriver.support.ui import WebDriverWait

_ACTIONS = {"system_tap", "system_alert", "return_to_app"}
_SURFACES = {"permission", "camera", "photo_picker", "file_picker"}
_OWNER = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+")
_LOCATORS = {"id", "accessibility_id", "xpath", "class_name", "android_uiautomator", "ios_predicate", "ios_class_chain"}
_PLATFORMS = {"android", "ios"}


class SystemUIBlocked(RuntimeError):
    """The expected system surface, control, or return could not be verified."""


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _locator(spec, *, shared=True):
    if not isinstance(spec, dict) or not spec:
        raise ValueError("A locator is required.")
    if shared and spec.keys() <= _PLATFORMS:
        for locator in spec.values():
            _locator(locator, shared=False)
    elif not isinstance(spec.get("strategy"), str) or spec["strategy"] not in _LOCATORS or not _text(spec.get("value")):
        raise ValueError("Use a supported locator strategy and a non-empty value.")


def is_system_step(step):
    return step.get("type") in _ACTIONS or "system" in step


def validate_scenario(scenario):
    for index, step in enumerate(scenario.get("steps", []), 1):
        if not isinstance(step, dict) or not is_system_step(step):
            continue
        kind = step.get("type")
        try:
            if "screenMap" in scenario:
                raise ValueError("System UI steps belong in explicit scenarios.")
            if kind not in _ACTIONS | {"checkpoint"}:
                raise ValueError("This action cannot carry a system surface.")
            if step.get("continueOnFailure"):
                raise ValueError("System UI steps must stop when verification fails.")
            timeout = step.get("timeout", 10)
            if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                    or not 0 < timeout <= 60 or not math.isfinite(timeout)):
                raise ValueError("Timeout must be greater than zero and at most 60 seconds.")
            if kind in {"return_to_app", "system_tap"}:
                _locator(step.get("locator"))
            if kind == "return_to_app":
                if "system" in step:
                    raise ValueError("Return verification uses the configured test app.")
                continue
            surface = step.get("system")
            if not isinstance(surface, dict) or surface.get("kind") not in _SURFACES:
                raise ValueError("Choose a permission, camera, photo_picker, or file_picker surface.")
            owner = surface.get("owner")
            if not _text(owner) or (owner != "${APP_ID}" and not _OWNER.fullmatch(owner)):
                raise ValueError("Specify the expected foreground package or bundle ID.")
            if kind == "system_alert":
                if (surface["kind"] != "permission"
                        or not _text(step.get("alertText")) or not _text(step.get("buttonLabel"))
                        or step.get("response") not in {"accept", "dismiss"}):
                    raise ValueError("Specify the OS permission owner, exact alert text, exact button label, and accept or dismiss response.")
                if set(step.get("platforms") or scenario.get("platforms") or _PLATFORMS) != {"ios"}:
                    raise ValueError("system_alert is iOS-only. Use system_tap on Android.")
            else:
                _locator(surface.get("marker"))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"System UI step {index}: {exc}") from exc


def _owner(driver, platform):
    if platform == "android":
        return driver.current_package
    return (driver.execute_script("mobile: activeAppInfo", {}) or {}).get("bundleId")


class SystemUI:
    def __init__(self, driver, platform, app_id, resolve_locator):
        if not app_id:
            raise SystemUIBlocked("The selected test app ID is required.")
        self.driver = driver
        self.platform = platform
        self.app_id = app_id
        self.resolve_locator = resolve_locator

    def _visible(self, spec, owner, *, enabled=False):
        strategy, value = self.resolve_locator(self.platform, spec)
        matches = [element for element in self.driver.find_elements(strategy, value)
                   if element.is_displayed()
                   and (self.platform != "android" or element.get_attribute("package") == owner)]
        if len(matches) > 1:
            raise SystemUIBlocked("The expected locator matched more than one displayed control.")
        if matches and (not enabled or matches[0].is_enabled()):
            return matches[0]
        return None

    def _wait(self, step, condition, failure):
        try:
            return WebDriverWait(self.driver, step.get("timeout", 10),
                                 ignored_exceptions=(StaleElementReferenceException, NoAlertPresentException)).until(
                lambda _driver: condition())
        except TimeoutException:
            raise SystemUIBlocked(failure) from None

    def _screen(self, surface):
        owner = self._expected_owner(surface)
        return owner if (_owner(self.driver, self.platform) == owner and
                         self._visible(surface["marker"], owner)) else None

    def _expected_owner(self, surface):
        return self.app_id if surface["owner"] == "${APP_ID}" else surface["owner"]

    def confirm(self, step):
        if not self._screen(step["system"]):
            raise SystemUIBlocked("The expected system screen is no longer visible.")

    def wait_for_screen(self, step):
        self._wait(step, lambda: self._screen(step["system"]),
                   "The expected system screen or marker was unavailable.")

    def execute(self, step):
        kind = step["type"]
        if kind == "return_to_app":
            self._wait(step, lambda: _owner(self.driver, self.platform) == self.app_id
                       and self.driver.query_app_state(self.app_id) == 4
                       and self._visible(step["locator"], self.app_id),
                       "The expected screen in the test app did not return.")
        elif kind == "system_alert":
            owner = self._expected_owner(step["system"])

            def expected_alert():
                return (_owner(self.driver, self.platform) == owner
                        and self.driver.switch_to.alert.text == step["alertText"]
                        and self.driver.execute_script("mobile: alert", {"action": "getButtons"}).count(step["buttonLabel"]) == 1)

            self._wait(step, expected_alert, "The expected iOS permission alert or button was unavailable.")
            if not expected_alert():
                raise SystemUIBlocked("The expected alert changed before the response.")
            self.driver.execute_script("mobile: alert", {"action": step["response"], "buttonLabel": step["buttonLabel"]})
        else:
            def target():
                owner = self._screen(step["system"])
                return self._visible(step["locator"], owner, enabled=True) if owner else None

            self._wait(step, target, "The expected system screen or actionable control was unavailable.")
            element = target()
            if not element or not self._screen(step["system"]):
                raise SystemUIBlocked("The expected system control changed before the tap.")
            element.click()
