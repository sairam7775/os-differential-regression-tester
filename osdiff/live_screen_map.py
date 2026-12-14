"""Observe an installed app without terminating or relaunching it."""

from selenium.common.exceptions import NoAlertPresentException

from osdiff import screen_map as mapping


def _back_control(control):
    if control["kind"] != "tap":
        return False
    labels = [control["label"], *(item["value"].rsplit(":id/", 1)[-1]
                                  for item in control["locators"] if item["strategy"] == "id")]
    return any(" ".join(word for word in mapping._words(label).split()
                        if word not in {"btn", "button", "icon"}) in {"back", "navigate up", "close", "cancel"}
               for label in labels)


class OpenScreenMap:
    def __init__(self, driver, platform, app_id, out_root, cfg, secrets, regions, progress, request_input):
        self.driver, self.platform, self.app_id = driver, platform, app_id
        self.out_root, self.cfg = out_root, mapping._app_policy(cfg, app_id)
        self.secrets, self.regions = secrets, regions
        self.progress, self.request_input = progress, request_input
        self.limits = mapping._mapping_limits(cfg)
        self.screens, self.states, self.seen = {}, {}, {}
        self.attempted = 0
        self.stop_reason = None
        self.ios_scope = False

    def _verify_foreground(self):
        if self.platform != "ios":
            mapping._require_unlocked(self.driver, self.platform)
            return
        if self.driver.query_app_state(self.app_id) != 4:
            raise mapping._UserActionRequired("Bring the baseline app to the foreground without closing it.")
        if not self.ios_scope and mapping.crawler._foreground_context(self.driver, "ios").get("bundleId") != self.app_id:
            # WDA may select SpringBoard when it did not launch the app itself.
            # Scope element queries only after verifying the app's real process state.
            self.driver.update_settings({"defaultActiveApplication": self.app_id})
            self.ios_scope = True
        if self.ios_scope:
            try:
                self.driver.switch_to.alert
            except NoAlertPresentException:
                return
            raise mapping._UserActionRequired("A dialog needs your input on the baseline device.")

    def _snapshot(self, route):
        prompted = set()
        while True:
            try:
                self._verify_foreground()
                state = mapping._read_after_transition(self.driver, self.platform, self.app_id, self.cfg, self.secrets)
                if state.user_action:
                    raise mapping._UserActionRequired(state.user_action, state.user_gate)
                if state.splash:
                    raise mapping.MappingBlocked("The app is still on its splash screen.")
                return state
            except mapping._UserActionRequired as issue:
                if not self.request_input or issue.gate in prompted:
                    raise
                prompted.add(issue.gate)
                if not self.request_input(str(issue), route, bool(self.screens)):
                    raise mapping.MappingBlocked("Operator skipped the device action.") from issue

    def _save(self, current, path):
        checkpoint = f"screen_{len(self.screens) + 1:04d}"
        capture = f"screens/{checkpoint}.png"

        def confirm():
            self._verify_foreground()
            observed = mapping.snapshot(self.driver, self.platform, self.app_id, self.cfg, self.secrets)
            if observed.user_action or observed.fingerprint != current.fingerprint:
                raise mapping.MappingBlocked("The screen changed while its screenshot was captured.")

        mapping._save_verified_screenshot(self.driver, self.out_root / capture, self.regions,
                                          strict=True, confirm=confirm)
        screen = {"id": checkpoint, "path": path, "capture": capture, "controls": current.controls}
        self.screens[checkpoint] = screen
        self.states[checkpoint] = current
        self.seen[current.fingerprint] = checkpoint
        self.progress(f"Mapped {len(self.screens)} screen state(s) without relaunching.")
        return screen

    def _move(self, state, control):
        self._verify_foreground()
        mapping._move(self.driver, self.platform, self.app_id, state, control, self.cfg)

    def _return(self, parent, destination, arrived, incoming, route):
        parent_state = self.states[parent["id"]]
        try:
            current = self._snapshot(route)
            if current.fingerprint == parent_state.fingerprint:
                return True
            if current.fingerprint == self.states[destination].fingerprint:
                # Use an inverse pager action only inside the same identified container.
                move = mapping._pager_direction(parent_state, incoming)
                reverse = ({"swipe_left": "swipe_right", "swipe_right": "swipe_left"}[move[0]], move[1]) if move else None
                targets = [c for c in current.controls if c["status"] == "unexplored"
                           and ((reverse and mapping._pager_direction(current, c) == reverse)
                                or _back_control(c))]
                targets.sort(key=lambda c: c["kind"] != "tap")
                if targets:
                    control = targets[0]
                    self._move(current, control)
                    returned = self._snapshot(route)
                    if returned.fingerprint == parent_state.fingerprint:
                        for recorded in arrived["controls"]:
                            if recorded["kind"] == control["kind"] and recorded.get("identity") == control["identity"]:
                                recorded.update(status="mapped", destination=parent["id"], reason=None)
                        return True
        except mapping.MappingBlocked:
            pass

        if self.request_input and self.request_input(
            "Return to the previous screen in the baseline app, then continue. The mapper could not verify a way back.",
            route, False,
        ):
            try:
                return self._snapshot(route).fingerprint == parent_state.fingerprint
            except mapping.MappingBlocked:
                pass
        return False

    def _explore(self, screen):
        path = screen["path"]
        if len(path) >= self.limits["maxDepth"]:
            return
        candidates = [(index, control) for index, control in enumerate(screen["controls"])
                      if control["status"] == "unexplored" and not _back_control(control)]
        candidates.sort(key=lambda item: item[1]["kind"] != "tap")
        for index, control in candidates[:self.limits["maxActionsPerScreen"]]:
            if (self.stop_reason or self.attempted >= self.limits["maxTotalPaths"]
                    or len(self.screens) >= self.limits["maxScreens"]):
                return
            child_path = [*path, {"screen": screen["id"], "control": index, "label": control["label"]}]
            route = " → ".join(["Current screen", *(ref["label"] for ref in child_path)])
            self.attempted += 1
            self.progress(f"Checking path {self.attempted} · {route}")
            try:
                state = self._snapshot(route)
                if state.fingerprint != self.states[screen["id"]].fingerprint:
                    raise mapping.MappingBlocked("The expected source screen changed.")
                self._move(state, control)
                current = self._snapshot(route)
                destination = self.seen.get(current.fingerprint)
                new = destination is None
                arrived = self._save(current, child_path) if new else self.screens[destination]
                destination = arrived["id"]
                control.update(status="unchanged" if destination == screen["id"] else "mapped",
                               destination=destination, reason=None)
                if new:
                    self._explore(arrived)
                    if self.stop_reason:
                        return
                if destination != screen["id"] and not self._return(screen, destination, arrived, control, route):
                    self.stop_reason = "Mapping stopped because the previous screen could not be verified."
                    return
            except Exception as exc:
                if not isinstance(exc, mapping.MappingBlocked):
                    reason = f"Appium action or capture failed ({type(exc).__name__})"
                else:
                    reason = str(exc)
                control.update(status="blocked", reason=reason)
                # A failed action can leave the known source intact. Other controls
                # are safe to inspect only if that source is still verified.
                try:
                    self._verify_foreground()
                    current = mapping.snapshot(self.driver, self.platform, self.app_id, self.cfg, self.secrets)
                    if not current.user_action and current.fingerprint == self.states[screen["id"]].fingerprint:
                        continue
                except Exception:
                    pass
                self.stop_reason = reason
                return

    def run(self):
        error = None
        try:
            root = self._save(self._snapshot("Open the baseline app"), [])
            self._explore(root)
        except mapping.MappingBlocked as exc:
            error = str(exc)
        mapping._finish_screens(self.screens, self.states, self.stop_reason or "Unexplored in the current app session")
        return {
            "version": 1, "appId": self.app_id, "platform": self.platform, "screens": list(self.screens.values()),
            "error": error, "coverageStatus": "PARTIAL", "replayVerified": False, "mappingMode": "keep_open",
            "coverageNote": "Observed in the open app. Routes were not verified from launch.",
            "attemptedPaths": self.attempted, "limits": self.limits, "resetIsolationStatus": "NO_RESET",
            "stopReason": self.stop_reason,
        }
