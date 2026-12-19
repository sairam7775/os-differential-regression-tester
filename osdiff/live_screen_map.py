"""Observe an installed app without terminating or relaunching it."""

import time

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
        self.cfg["rotatingBanner"] = cfg.get("screenMapRotatingBanner", {}).get(app_id)
        self.secrets, self.regions = secrets, regions
        self.progress, self.request_input = progress, request_input
        self.limits = mapping._mapping_limits(cfg)
        self.screens, self.states, self.seen = {}, {}, {}
        self.attempted = 0
        self.stop_reason = None
        self.ios_scope = False
        self.transitions = []

    def _record(self, source, control, destination):
        control.update(status="unchanged" if destination == source["id"] else "mapped",
                       destination=destination, reason=None)
        self.transitions.append({"from": source["id"], "label": control["label"], "to": destination})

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

    def _snapshot(self, route, *, expected=None, can_skip=None):
        attempts = {}
        if can_skip is None:
            can_skip = bool(self.screens)
        while True:
            try:
                self._verify_foreground()
                state = mapping._read_after_transition(self.driver, self.platform, self.app_id, self.cfg, self.secrets)
                if state.user_action:
                    raise mapping._UserActionRequired(state.user_action, state.user_gate)
                if state.splash:
                    raise mapping.MappingBlocked("The app is still on its splash screen.")
                if expected and state.fingerprint != self.states[expected["id"]].fingerprint:
                    name = self.states[expected["id"]].headings[0][:80]
                    raise mapping._UserActionRequired(
                        f"The expected source screen changed. Return to {name} in the baseline app before continuing.",
                        "source",
                    )
                return state
            except mapping._UserActionRequired as issue:
                if not self.request_input:
                    raise
                key = issue.gate or str(issue)
                attempts[key] = attempts.get(key, 0) + 1
                if attempts[key] > 3:
                    raise mapping.MappingBlocked("Device input was still required after three checks. " + str(issue))
                message = str(issue)
                if attempts[key] > 1:
                    message = f"The device still needs attention (check {attempts[key]} of 3). " + message
                if can_skip:
                    message += " To skip this route, return to the previous screen on the device first."
                if not self.request_input(message, route, can_skip):
                    if not can_skip:
                        raise mapping.MappingStopped("Mapping stopped by the operator.")
                    raise mapping.MappingBlocked("Operator skipped the device action.") from issue

    def _observe(self, current, path):
        checkpoint = f"screen_{len(self.screens) + 1:04d}"
        capture = f"screens/{checkpoint}.png"

        for attempt in range(2):
            try:
                current = mapping._capture_destination(
                    self.driver, self.platform, self.app_id, self.cfg, self.secrets, self.regions,
                    self.out_root / capture, current, self.seen, after_navigation=True, interactive=True,
                    verify_foreground=self._verify_foreground,
                )
                break
            except mapping._UserActionRequired:
                if attempt or not self.request_input:
                    raise
                route = " → ".join(["Current screen", *(ref["label"] for ref in path)])
                current = self._snapshot(route)
        if destination := self.seen.get(current.fingerprint):
            return self.screens[destination], False
        mapping._exclude_external_routes(current, path, self.cfg)
        screen = {"id": checkpoint, "path": path, "capture": capture, "controls": current.controls}
        self.screens[checkpoint] = screen
        self.states[checkpoint] = current
        self.seen[current.fingerprint] = checkpoint
        self.progress(f"Mapped {len(self.screens)} screen state(s) without relaunching.")
        return screen, True

    def _move(self, state, control):
        self._verify_foreground()
        mapping._move(self.driver, self.platform, self.app_id, state, control, self.cfg)

    def _resume(self, screen, ancestor):
        """Re-enter a skipped menu via its observed route, verifying each hop."""
        path = screen["path"]
        start = next(i for i, ref in enumerate(path) if ref["screen"] == ancestor)
        if self.attempted + len(path) - start >= self.limits["maxTotalPaths"]:
            return False
        for ref, target in zip(path[start:], [r["screen"] for r in path[start + 1:]] + [screen["id"]]):
            source = self.screens[ref["screen"]]
            control = source["controls"][ref["control"]]
            if control.get("destination") != target:
                return False
            route = "Return via " + control["label"]
            current = self._snapshot(route, expected=source, can_skip=False)
            self.attempted += 1
            self.progress(route)
            self._move(current, control)
            observed = self.seen.get(self._snapshot(route).fingerprint)
            if observed != target:
                self.stop_reason = "Could not verify the return route to " + target
                return False
            self.transitions.append({"from": source["id"], "label": control["label"], "to": target})
        return True

    def _return(self, parent, destination, arrived, incoming, route):
        parent_state = self.states[parent["id"]]
        ancestors = {parent["id"], *(ref["screen"] for ref in parent["path"])}
        try:
            current = self._snapshot(route, can_skip=False)
            observed = self.seen.get(current.fingerprint)
            if observed in ancestors:
                return observed
            if current.fingerprint == self.states[destination].fingerprint:
                mapping._exclude_external_routes(current, arrived["path"], self.cfg)
                # Back can leave the entire activity after a vertical scroll.
                # Only reverse within the same uniquely identified native container.
                if incoming["kind"] == "scroll_down":
                    containers = [c for c in current.controls if c["kind"] == "scroll_down"
                                  and c["status"] == "unexplored" and c["identity"] == incoming["identity"]
                                  and any(loc["strategy"] == "id" for loc in c["locators"])]
                    if len(containers) == 1:
                        self._verify_foreground()
                        mapping._foreground(self.driver, self.platform, self.app_id)
                        mapping._scroll(self.driver, containers[0]["bounds"], "scroll_up")
                        time.sleep(float(self.cfg.get("settleSeconds", .6)))
                        returned = self._snapshot(route, can_skip=False)
                        observed = self.seen.get(returned.fingerprint)
                        if observed in ancestors:
                            self.transitions.append({"from": destination, "label": "Scroll up", "to": observed})
                            return observed
                        raise mapping.MappingBlocked("Scroll did not return to a verified screen.")
                # Use an inverse pager action only inside the same identified container.
                move = mapping._pager_direction(parent_state, incoming)
                reverse = ({"swipe_left": "swipe_right", "swipe_right": "swipe_left"}[move[0]], move[1]) if move else None
                targets = [c for c in current.controls if c["status"] == "unexplored"
                           and ((reverse and mapping._pager_direction(current, c) == reverse)
                                or _back_control(c))]
                targets.sort(key=lambda c: (_back_control(c), c["kind"] != "tap"))
                if targets:
                    control = targets[0]
                    self._move(current, control)
                    returned = self._snapshot(route, can_skip=False)
                    observed = self.seen.get(returned.fingerprint)
                    if observed in ancestors:
                        for recorded in arrived["controls"]:
                            if recorded["kind"] == control["kind"] and recorded.get("identity") == control["identity"]:
                                self._record(arrived, recorded, observed)
                        return observed
        except mapping.MappingBlocked:
            pass

        if self.request_input and self.request_input(
            "Return to the previous screen in the baseline app, then continue. Look for " +
            parent_state.headings[0][:80] + ".",
            route, False,
        ):
            try:
                observed = self.seen.get(self._snapshot(route, can_skip=False).fingerprint)
                if observed in ancestors:
                    return observed
            except mapping.MappingBlocked:
                pass
        return None

    def _explore(self, screen, skipped_taps=()):
        path = screen["path"]
        skipped_taps = set(skipped_taps)
        if len(path) >= self.limits["maxDepth"]:
            return
        candidates = mapping._ranked_controls(self.states[screen["id"]], path, self.screens)
        static_titles = self.cfg.get("screenMapStaticDocuments", {}).get(self.app_id, [])
        static_document = any(title in static_titles for title in self.states[screen["id"]].headings)
        # Visit read-only documents before settings that may need a decision.
        documents = {"licenses", "open source licenses", "terms of use"}
        candidates.sort(key=lambda entry: not (
            entry[0] == mapping._RoutePriority.NEW_TAP and mapping._words(entry[2]["label"]) in documents
        ))
        has_back = any(_back_control(c) for _, _, c in candidates)
        attempted_here = 0
        for rank, index, control in candidates:
            if control["kind"] == "tap" and control["identity"] in skipped_taps:
                control.update(status="blocked", reason="Operator skipped this control earlier in the same menu")
                continue
            if static_document and control["kind"] == "scroll_down":
                control["reason"] = "Read-only document captured without scrolling its text"
                continue
            if _back_control(control):
                continue
            if has_back and path and control["label"] == "Home":
                control["reason"] = "Prefer the screen's Back control to return to its parent"
                continue
            if control["status"] != "unexplored" or mapping._already_navigated(self.states[screen["id"]], control):
                continue
            if rank == mapping._RoutePriority.REPEATED:
                control["reason"] = "Already present on an earlier screen in this route"
                continue
            if attempted_here >= self.limits["maxActionsPerScreen"]:
                return
            if (self.stop_reason or self.attempted >= self.limits["maxTotalPaths"]
                    or len(self.screens) >= self.limits["maxScreens"]):
                return
            child_path = [*path, {"screen": screen["id"], "control": index, "label": control["label"]}]
            route = " → ".join(["Current screen", *(ref["label"] for ref in child_path)])
            self.attempted += 1
            attempted_here += 1
            self.progress(f"Checking path {self.attempted} · {route}")
            try:
                state = self._snapshot(route, expected=screen, can_skip=False)
                self._move(state, control)
                current = self._snapshot(route)
                if current.fingerprint == state.fingerprint and self.cfg.get("settleSeconds", .6):
                    # A delayed activity can leave the source visible on the first read.
                    time.sleep(float(self.cfg.get("settleSeconds", .6)))
                    current = self._snapshot(route)
                arrived, new = self._observe(current, child_path)
                destination = arrived["id"]
                self._record(screen, control, destination)
                if any(ref["screen"] == destination for ref in path):
                    return destination
                if destination == screen["id"]:
                    continue
                carry = skipped_taps if control["kind"] == "scroll_down" else ()
                resumed = self._explore(arrived, carry) if new else None
                if self.stop_reason:
                    return
                if not resumed:
                    resumed = self._return(screen, destination, arrived, control, route)
                    if not resumed:
                        self.stop_reason = "Mapping stopped because the previous screen could not be verified."
                        return
                if resumed != screen["id"]:
                    remaining = any(other["status"] == "unexplored" and other_rank < mapping._RoutePriority.REPEATED
                                    for other_rank, _, other in candidates)
                    if not remaining or not self._resume(screen, resumed):
                        return resumed
            except mapping.MappingStopped:
                raise
            except Exception as exc:
                if not isinstance(exc, mapping.MappingBlocked):
                    reason = f"Appium action or capture failed ({type(exc).__name__})"
                else:
                    reason = str(exc)
                if control.get("destination"):
                    self.stop_reason = reason
                    return
                status = "blocked" if isinstance(exc, mapping.MappingBlocked) else "failed"
                control.update(status=status, reason=reason)
                if reason == "Operator skipped the device action." and control["kind"] == "tap":
                    skipped_taps.add(control["identity"])
                # A failed action can leave the known source intact. Other controls
                # are safe to inspect only if that source is still verified.
                try:
                    self._verify_foreground()
                    current = mapping.snapshot(self.driver, self.platform, self.app_id, self.cfg, self.secrets)
                    if not current.user_action and current.fingerprint == self.states[screen["id"]].fingerprint:
                        continue
                    if self.request_input and reason == "Operator skipped the device action.":
                        self._snapshot(route, expected=screen, can_skip=False)
                        continue
                except mapping.MappingStopped:
                    raise
                except Exception:
                    pass
                self.stop_reason = reason
                return

    def run(self):
        error = None
        try:
            root, _ = self._observe(self._snapshot("Open the baseline app"), [])
            self._explore(root)
        except mapping.MappingStopped as exc:
            self.stop_reason = str(exc)
            if not self.screens:
                error = self.stop_reason
        except mapping.MappingBlocked as exc:
            error = str(exc)
        mapping._finish_screens(self.screens, self.states, self.stop_reason or "Unexplored in the current app session")
        return {
            "version": 1, "appId": self.app_id, "platform": self.platform, "screens": list(self.screens.values()),
            "error": error, "coverageStatus": "PARTIAL", "replayVerified": False, "mappingMode": "keep_open",
            "coverageNote": "Observed in the open app. Routes were not verified from launch.",
            "attemptedPaths": self.attempted, "limits": self.limits, "resetIsolationStatus": "NO_RESET",
            "stopReason": self.stop_reason, "transitions": self.transitions,
        }
