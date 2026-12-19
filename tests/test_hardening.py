"""Synthetic crawler, report, and infrastructure regression checks.

Pillow is required for image fixtures. No physical devices are exercised.
"""

import json
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from osdiff import crawler
from osdiff.compare import compare_platform, write_report
from osdiff.fsutil import redact_values


class CrawlerHardeningTests(unittest.TestCase):
    def test_deny_keyword_wins_over_continue(self):
        cfg = {"denyKeywords": [r"\bpay\b", r"\bprint\b"], "allowKeywords": [r"\bcontinue\b"]}
        self.assertIsNotNone(crawler._danger_reason("Continue to Pay", cfg))
        self.assertIsNotNone(crawler._danger_reason("Continue to Print", cfg))

    def test_required_denies_cover_control_labels_and_resource_ids(self):
        for label in ("Unpair", "disconnectDevice", "Subscribe", "Checkout", "Upgrade",
                      "Transfer", "Add printer", "reconnect_printer"):
            with self.subTest(label=label):
                self.assertIsNotNone(crawler._danger_reason(label, {}))

    def test_password_rules_verify_both_declared_and_live_secure_fields(self):
        cfg = {"autoInputRules": [{"pattern": "password|pin", "env": "TEST_USER_PASSWORD"}]}
        driver = Mock()
        field = ('<hierarchy><node class="android.widget.EditText" resource-id="example.app:id/{}" '
                 'password="{}" bounds="[0,0][24,24]"/></hierarchy>')
        with (
            patch.dict(os.environ, {"TEST_USER_PASSWORD": "sample-credential"}),
            patch.object(crawler, "_verified_control", return_value=driver) as resolve,
        ):
            self.assertFalse(crawler.fill_known_inputs(driver, "android", field.format("shipping", "false"), cfg)[0])
            resolve.assert_not_called()
            driver.get_attribute.return_value = "false"
            self.assertFalse(crawler.fill_known_inputs(driver, "android", field.format("password", "true"), cfg)[0])
            driver.send_keys.assert_not_called()
            driver.get_attribute.return_value = "true"
            self.assertTrue(crawler.fill_known_inputs(driver, "android", field.format("password", "true"), cfg)[0])
            driver.send_keys.assert_called_once_with("sample-credential")

    def test_legacy_crawl_stops_at_external_foreground(self):
        source = ('<hierarchy><node class="Button" resource-id="options" text="System options" '
                  'clickable="true" bounds="[0,0][16,16]"/></hierarchy>')
        driver = Mock(current_package="example.app", current_activity=".Root", page_source=source)
        driver.save_screenshot.side_effect = lambda path: Image.new("RGB", (16, 16)).save(path) is None
        driver.get_window_size.return_value = {"width": 16, "height": 16}
        cfg = {"settleSeconds": 0, "allowedSystemPackages": {"android": ["com.android.settings"]}}
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(crawler, "_new_driver", return_value=driver),
            patch.object(crawler, "_prepare_path", return_value=True),
            patch.object(crawler, "execute_action", side_effect=lambda *_a, **_kw:
                         setattr(driver, "current_package", "com.android.settings")) as execute,
        ):
            graph = crawler.crawl_baseline("", {"appPackage": "example.app"}, "android", Path(folder), cfg)
            self.assertEqual(graph["coverageStatus"], "PARTIAL")
            self.assertEqual(graph["discoveredScreens"], 1)
            self.assertEqual(len(graph["replayFailures"]), 1)
            execute.assert_called_once()
            driver.save_screenshot.assert_called_once()

    def test_opaque_and_unsupported_containers_are_reported_as_blocked(self):
        for role in ("android.view.View", "androidx.viewpager.widget.ViewPager", "android.webkit.WebView"):
            with self.subTest(role=role):
                self.assertTrue(crawler.discover_actions(f'<hierarchy><node class="{role}"/></hierarchy>', "android", {})[1])

    def test_ios_fingerprint_is_stable_after_relaunch(self):
        source = '<AppiumAUT><node type="XCUIElementTypeButton" label="Settings"/></AppiumAUT>'
        self.assertEqual(
            crawler.state_fingerprint(source, {}, {"bundleId": "example.app", "pid": 1}),
            crawler.state_fingerprint(source, {}, {"bundleId": "example.app", "pid": 2}),
        )

    def test_candidate_replay_checks_destination_and_preserves_failed_captures(self):
        platform = "android"
        runtime = {"appPackage": "example.app"}
        requested = '<hierarchy><node class="Text" resource-id="title" text="Settings"/></hierarchy>'
        wrong = '<hierarchy><node class="Text" resource-id="title" text="Help"/></hierarchy>'
        context = {"package": "example.app", "activity": ".Root"}
        graph = {"screens": [{"checkpoint": "settings", "markers": sorted(crawler._screen_markers(requested, platform, {})),
                              "stateFingerprint": crawler.state_fingerprint(requested, {}, context)}],
                 "discoveredScreens": 1, "coverageStatus": "COMPLETE_WITHIN_POLICY", "resetIsolationStatus": "DETERMINISTIC"}
        driver = Mock(current_package="example.app", current_activity=".Root", page_source=wrong)
        driver.save_screenshot.side_effect = lambda path: Image.new("RGB", (16, 16)).save(path) is None
        driver.get_window_size.return_value = {"width": 16, "height": 16}
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(crawler, "_new_driver", return_value=driver),
            patch.object(crawler, "_prepare_path", return_value=True),
        ):
            out = Path(folder)
            replay = crawler.replay_candidate_graph("", runtime, platform, graph, out, {"settleSeconds": 0})
            self.assertEqual(crawler.coverage_summary(graph, replay)["coverageStatus"], "PARTIAL")
            self.assertEqual(replay["reproducedScreens"], 0)
            self.assertTrue((out / "auto_crawl/settings/screen.png").exists())
            driver.page_source = requested.replace('class="Text"', 'class="TextView"')
            replay = crawler.replay_candidate_graph("", runtime, platform, graph, out, {"settleSeconds": 0})
            self.assertEqual(crawler.coverage_summary(graph, replay)["coverageStatus"], "COMPLETE_WITHIN_POLICY")

    def test_capture_error_keeps_prior_screens_and_marks_partial_coverage(self):
        source = ('<hierarchy><node class="Button" resource-id="settings" text="Settings" '
                  'clickable="true" bounds="[0,0][16,16]"/></hierarchy>')
        destination = '<hierarchy><node class="Text" text="Settings details"/></hierarchy>'
        driver = Mock(current_package="example.app", current_activity=".Root", page_source=source)
        driver.get_window_size.return_value = {"width": 16, "height": 16}

        def screenshot(path):
            if driver.save_screenshot.call_count == 1:
                Image.new("RGB", (16, 16)).save(path)
                return True
            return False

        driver.save_screenshot.side_effect = screenshot
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(crawler, "_new_driver", return_value=driver),
            patch.object(crawler, "_prepare_path", return_value=True),
            patch.object(crawler, "execute_action", side_effect=lambda *_a, **_kw:
                         setattr(driver, "page_source", destination)),
        ):
            out = Path(folder)
            graph = crawler.crawl_baseline("", {"appPackage": "example.app"}, "android", out, {"settleSeconds": 0})
            self.assertEqual(graph["coverageStatus"], "PARTIAL")
            self.assertEqual(graph["discoveredScreens"], 1)
            self.assertEqual(len(graph["replayFailures"]), 1)
            summary, = json.loads((out / "run-summary.json").read_text())
            checkpoint, = summary["checkpointsCaptured"]
            self.assertTrue((out / "auto_crawl" / checkpoint / "screen.png").is_file())

    def test_action_truncation_is_recorded(self):
        xml = '''<hierarchy>
          <node class="android.widget.Button" text="Home" clickable="true" bounds="[0,0][10,10]"/>
          <node class="android.widget.Button" text="Details" clickable="true" bounds="[10,0][20,10]"/>
        </hierarchy>'''
        actions, blocked, _ = crawler.discover_actions(xml, "android", {"maxActionsPerScreen": 1, "safeMode": True})
        self.assertEqual(len(actions), 1)
        self.assertTrue(any(x.get("reason") == "actions_truncated" for x in blocked))

    def test_android_fingerprint_distinguishes_text_only_pages(self):
        cfg = {"fingerprintAttributes": ["class", "resource-id", "text"]}
        a = '<hierarchy><node class="TextView" resource-id="title" text="Page one"/></hierarchy>'
        b = '<hierarchy><node class="TextView" resource-id="title" text="Page two"/></hierarchy>'
        self.assertNotEqual(crawler.state_fingerprint(a, cfg), crawler.state_fingerprint(b, cfg))

    def test_missing_ordinal_does_not_fall_back_to_first_element(self):
        with patch.object(crawler, "_find_elements", return_value=[object()]):
            action = {"ordinal": 1, "locators": [{"strategy": "id", "value": "same"}]}
            self.assertIsNone(crawler._find_for_action(object(), action))

    def test_safe_mode_verifies_duplicate_locator_and_never_retries_a_click_as_a_gesture(self):
        xml = ('<hierarchy><node class="Button" resource-id="shared" text="Restricted" '
               'clickable="true" bounds="[0,0][10,10]"/><node class="Button" resource-id="shared" '
               'text="Details" clickable="true" bounds="[10,0][20,10]"/></hierarchy>')
        cfg = {"denyKeywords": [r"\brestricted\b"]}
        actions, blocked, _ = crawler.discover_actions(xml, "android", cfg)
        action, = actions
        self.assertEqual(blocked[0]["label"], "Restricted")
        driver = Mock(page_source=xml)
        first, second = Mock(), Mock()
        for element, label in ((first, "Restricted"), (second, "Details")):
            element.get_attribute.side_effect = {
                "class": "Button", "resource-id": "shared", "text": label, "clickable": "true",
            }.get
            element.is_enabled.return_value = element.is_displayed.return_value = True
        driver.find_elements.return_value = [first, second]
        crawler.execute_action(driver, "android", action, 0, cfg=cfg)
        second.click.assert_called_once()
        first.click.assert_not_called()

        second.click.reset_mock()
        for unavailable in ([first], [second, second]):
            driver.find_elements.return_value = unavailable
            with self.assertRaisesRegex(RuntimeError, "unique, safe"):
                crawler.execute_action(driver, "android", action, 0, cfg=cfg)
        second.click.assert_not_called()

        driver.find_elements.return_value = [second]
        second.click.side_effect = RuntimeError("transport failed")
        with self.assertRaisesRegex(RuntimeError, "transport failed"):
            crawler.execute_action(driver, "android", action, 0, cfg=cfg)
        second.click.assert_called_once()
        driver.execute_script.assert_not_called()

    def test_safe_mode_blocks_a_disabled_ios_control(self):
        xml = ('<AppiumAUT><XCUIElementTypeButton type="XCUIElementTypeButton" name="Details" '
               'label="Details" enabled="true" visible="true" x="0" y="0" width="20" height="20"/></AppiumAUT>')
        action, = crawler.discover_actions(xml, "ios", {})[0]
        driver = Mock()
        button = Mock()
        button.get_attribute.side_effect = {
            "type": "XCUIElementTypeButton", "name": "Details", "label": "Details",
        }.get
        button.is_enabled.return_value = False
        driver.find_elements.return_value = [button]
        with self.assertRaisesRegex(RuntimeError, "unique, safe"):
            crawler.execute_action(driver, "ios", action, 0)
        button.click.assert_not_called()

    def test_missing_control_is_distinct_from_transport_failure(self):
        source = ('<hierarchy><node class="Button" resource-id="home" text="Home" '
                  'clickable="true" bounds="[0,0][16,16]"/></hierarchy>')
        action, = crawler.discover_actions(source, "android", {})[0]
        driver = Mock()
        driver.find_elements.return_value = []
        with self.assertRaises(crawler.CrawlNavigationError):
            crawler.execute_action(driver, "android", action, 0)
        driver.find_elements.side_effect = OSError("connection unavailable")
        with self.assertRaises(OSError):
            crawler.execute_action(driver, "android", action, 0)

    def test_candidate_replay_collects_intermediate_and_final_input_blockers(self):
        driver = Mock(page_source="<hierarchy/>")
        blocker = {"reason": "input_not_verified"}
        graph = {"screens": [{"checkpoint": "home"}], "discoveredScreens": 1,
                 "coverageStatus": "COMPLETE_WITHIN_POLICY", "resetIsolationStatus": "DETERMINISTIC"}
        trace = [{"index": 0, "blockedInputs": [blocker]}]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(crawler, "_new_driver", return_value=driver),
            patch.object(crawler, "replay_path", return_value=(driver, trace, None, True)),
            patch.object(crawler, "fill_known_inputs", return_value=([], [blocker])),
            patch.object(crawler, "_foreground_context", return_value={"package": "example.app"}),
            patch.object(crawler, "_save_checkpoint"),
        ):
            result = crawler.replay_candidate_graph("fake", {"appPackage": "example.app"}, "android", graph,
                                                    Path(directory), {"settleSeconds": 0})
        self.assertEqual(result["blockedInputs"], [
            {"checkpoint": "home", "step": 0, **blocker},
            {"checkpoint": "home", **blocker},
        ])
        self.assertEqual(crawler.coverage_summary(graph, result)["coverageStatus"], "PARTIAL")

    def test_report_requires_complete_automatic_evidence_on_both_targets(self):
        baseline = {"coverageStatus": "COMPLETE_WITHIN_POLICY", "resetIsolationStatus": "DETERMINISTIC",
                    "discoveredScreens": 2}
        candidate = {"reproducedScreens": 2, "deterministicReset": True, "failedPaths": [], "blockedInputs": []}
        cases = (
            ({"deterministicReset": False}, "NON_DETERMINISTIC"),
            ({"blockedInputs": [{"reason": "input_not_verified"}]}, "DETERMINISTIC"),
            ({"failedPaths": [{"checkpoint": "settings"}]}, "DETERMINISTIC"),
            ({"reproducedScreens": 1}, "DETERMINISTIC"),
        )
        with tempfile.TemporaryDirectory() as directory:
            for override, reset in cases:
                with self.subTest(override=override):
                    coverage = crawler.coverage_summary(baseline, {**candidate, **override})
                    self.assertEqual((coverage["coverageStatus"], coverage["resetIsolationStatus"]), ("PARTIAL", reset))
                    summary = write_report(Path(directory), [], "Test", coverage={"android": coverage})
                    self.assertEqual(summary["overallStatus"], "INVALID")
        self.assertEqual(crawler.coverage_summary(baseline, candidate)["coverageStatus"], "COMPLETE_WITHIN_POLICY")
        baseline["blockedInputs"] = [{"reason": "input_not_verified"}]
        self.assertEqual(crawler.coverage_summary(baseline, candidate)["coverageStatus"], "PARTIAL")

    def test_replay_failure_forces_partial_coverage(self):
        fake_driver = object()
        with tempfile.TemporaryDirectory() as td, \
             patch.object(crawler, "_new_driver", return_value=fake_driver), \
             patch.object(crawler, "replay_path", return_value=(None, [], "boom", False)), \
             patch.object(crawler, "_close_driver"):
            graph = crawler.crawl_baseline(
                "http://127.0.0.1:4723",
                {"appPackage": "com.example", "udid": "X"},
                "android", Path(td), {"maxScreens": 5, "maxDepth": 2, "maxTotalPaths": 3},
            )
            self.assertEqual(graph["coverageStatus"], "PARTIAL")
            self.assertEqual(graph["baselineReplayFailures"], 1)

    def test_checkpoint_persists_action_trace(self):
        class Driver:
            page_source = '<hierarchy><node text="some &amp; value"/></hierarchy>'
            def save_screenshot(self, path): Image.new("RGB", (10, 10), "white").save(path)
            def get_window_size(self): return {"width": 10, "height": 10}
        trace = [{"status": "passed", "durationSeconds": 1.2, "action": {"kind": "tap"}}]
        with tempfile.TemporaryDirectory() as td:
            crawler._save_checkpoint(
                Driver(), "android", "cp", "abc", [{"label": "some & value"}], Path(td),
                {"autoInputRules": [{"value": "some & value"}]}, recent_actions=trace,
                metadata={"error": "some & value"},
            )
            state = json.loads((Path(td)/"auto_crawl"/"cp"/"state.json").read_text())
            source = (Path(td)/"auto_crawl"/"cp"/"source.xml").read_text()
            self.assertEqual(state["recentActions"], trace)
            self.assertEqual(ElementTree.fromstring(source)[0].get("text"), "<REDACTED>")
            self.assertNotIn("some & value", json.dumps(state))

    def test_android_clear_data_reset_is_deterministic(self):
        class Driver:
            def terminate_app(self, app): return True
            def activate_app(self, app): return True
            @property
            def current_package(self): return "com.example"
            @property
            def current_activity(self): return ".MainActivity"
        completed = subprocess.CompletedProcess(["adb"], 0, stdout="Success\n", stderr="")
        runtime = {"appPackage":"com.example","udid":"SERIAL","resetStrategy":"android_clear_data","adbPath":"adb"}
        with patch.object(crawler.subprocess, "run", return_value=completed) as run:
            deterministic = crawler._prepare_path(Driver(), runtime, "android", {"settleSeconds":0, "resetTimeoutSeconds":5})
        self.assertTrue(deterministic)
        self.assertIn("pm", run.call_args.args[0])
        self.assertIn("clear", run.call_args.args[0])

    def test_unknown_ios_foreground_is_rejected(self):
        class Driver:
            def execute_script(self, name, args): return {"bundleId":"com.other.app"}
        with self.assertRaises(RuntimeError):
            crawler._assert_allowed_foreground(
                Driver(), "ios", {"bundleId":"com.example"}, {"allowedSystemPackages":{"ios":[]}}
            )

    def test_action_trace_drives_duration_regression(self):
        cfg = {
            "pixelThreshold":18, "visualBlurRadius":0, "changedPixelRatioWarning":0.01,
            "changedPixelRatioFailure":0.05, "meanDifferenceWarning":0.015,
            "durationRegressionFactor":1.75, "minimumDurationRegressionSeconds":1.0,
            "hierarchyChangeWarningRatio":0.15, "ignoreRegions":{"android":[]},
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for target, duration in (("baseline", 1.0), ("candidate", 3.0)):
                base = root/"android"/target
                cp = base/"auto_crawl"/"home"
                cp.mkdir(parents=True)
                (base/"run-summary.json").write_text(json.dumps([{"scenario":"auto_crawl","status":"passed"}]))
                Image.new("RGB", (10,10), "white").save(cp/"screen.png")
                (cp/"source.xml").write_text('<hierarchy><node class="Button" resource-id="x"/></hierarchy>')
                (cp/"state.json").write_text(json.dumps({
                    "scenario":"auto_crawl", "checkpoint":"home", "platform":"android",
                    "recentActions":[{"status":"passed","durationSeconds":duration,
                                      "durationSamples":[duration, duration, 30]}], "assertions":[]
                }))
            results = compare_platform(root, "android", cfg, root/"report")
            cp = next(x for x in results if x["checkpoint"] == "home")
            self.assertIn("performance_regression", cp["reasons"])
            self.assertEqual(cp["comparisonStatus"], "REVIEW")


class ReportHardeningTests(unittest.TestCase):
    def test_redaction_handles_assertion_and_log_escaping(self):
        secret = "fixture\\line\nÅ"
        raw = f"{secret} {secret!r} {json.dumps(secret)}"
        scrubbed = redact_values(raw, [secret])
        self.assertEqual(scrubbed.count("<REDACTED>"), 3)
        self.assertNotIn("fixture", scrubbed)

    def test_partial_coverage_makes_report_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            summary = write_report(
                Path(td), [], "Test",
                coverage={"android": {"coverageStatus": "PARTIAL", "coverageNote": "blocked"}},
            )
            self.assertEqual(summary["overallStatus"], "INVALID")
            self.assertTrue(summary["coverageInvalid"])
            html = (Path(td)/"index.html").read_text()
            self.assertIn("INVALID comparison", html)

    def test_malformed_hierarchy_is_invalid_not_identical(self):
        cfg = {
            "pixelThreshold": 18, "visualBlurRadius": 0,
            "changedPixelRatioWarning": 0.01, "changedPixelRatioFailure": 0.05,
            "meanDifferenceWarning": 0.015, "durationRegressionFactor": 1.75,
            "minimumDurationRegressionSeconds": 1.0, "hierarchyChangeWarningRatio": 0.15,
            "ignoreRegions": {"android": []},
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for target in ("baseline", "candidate"):
                base = root/"android"/target
                (base/"auto_crawl"/"home").mkdir(parents=True)
                (base/"run-summary.json").write_text(json.dumps([{"scenario":"auto_crawl","status":"passed"}]))
                Image.new("RGB", (10,10), "white").save(base/"auto_crawl"/"home"/"screen.png")
                (base/"auto_crawl"/"home"/"state.json").write_text(json.dumps({"scenario":"auto_crawl","checkpoint":"home","platform":"android","recentActions":[],"assertions":[]}))
            (root/"android"/"baseline"/"auto_crawl"/"home"/"source.xml").write_text("<broken")
            (root/"android"/"candidate"/"auto_crawl"/"home"/"source.xml").write_text("<also-broken")
            results = compare_platform(root, "android", cfg, root/"report")
            cp = next(x for x in results if x["checkpoint"] == "home")
            self.assertEqual(cp["comparisonStatus"], "INVALID")
            self.assertIn("hierarchy_capture_invalid", cp["reasons"])


class InfrastructureHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("osdiff_cli_hardened", ROOT / "osdiff.py")
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def test_device_command_timeout_becomes_runtime_error(self):
        from osdiff import devices
        with patch.object(devices.subprocess, "run", side_effect=subprocess.TimeoutExpired(["adb"], 1)):
            with self.assertRaises(RuntimeError):
                devices._run(["adb"], timeout=1)

    def test_retention_preserves_approved_maps_and_active_inputs(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(self.cli, "TOOL_ROOT", Path(folder)):
            runs = Path(folder) / "runs"
            approved = runs / "map/mapping/approved-scenario.json"
            active = runs / "active/fixture.png"
            obsolete = runs / "obsolete/report.png"
            for artifact in (approved, active, obsolete):
                artifact.parent.mkdir(parents=True)
                artifact.touch()
            old = time.time() - 86400 * 10
            for run in runs.iterdir():
                os.utime(run, (old, old))
            self.cli._new_run_root(cfg={"artifactPrivacy": {"retentionDays": 1}}, protected_paths=[active])
            self.assertTrue(approved.is_file())
            self.assertTrue(active.is_file())
            self.assertFalse(obsolete.exists())

    def test_ios_preparation_cleans_up_only_a_simulator_started_by_the_run(self):
        from osdiff import devices

        for preexisting_state in ("Shutdown", "Booted"):
            simulator = {"name": "test-sim", "udid": "fixture", "isAvailable": True, "state": preexisting_state}
            with (
                self.subTest(preexisting_state=preexisting_state),
                patch.object(devices.platform, "system", return_value="Darwin"),
                patch.object(devices, "_matching_ios_runtime", return_value={"identifier": "runtime"}),
                patch.object(devices, "_run", side_effect=[
                    '{"devicetypes":[{"name":"Test Phone","identifier":"phone"}]}',
                    json.dumps({"devices": {"runtime": [simulator]}}),
                    *(["", RuntimeError("bootstatus timed out"), ""] if preexisting_state == "Shutdown"
                      else [RuntimeError("bootstatus timed out")]),
                ]) as simctl,
            ):
                with self.assertRaisesRegex(RuntimeError, "bootstatus timed out"):
                    devices.prepare_ios("1", "Test Phone", "test-sim", recreate=False)
                operations = [call.args[0][2] for call in simctl.call_args_list]
                self.assertEqual(operations, ["list", "list", "boot", "bootstatus", "shutdown"]
                                 if preexisting_state == "Shutdown" else ["list", "list", "bootstatus"])

    def test_run_lock_blocks_second_writer(self):
        cli = self.cli
        with tempfile.TemporaryDirectory() as td, patch.object(cli, "TOOL_ROOT", Path(td)):
            lock = cli._acquire_run_lock()
            try:
                with self.assertRaises(RuntimeError):
                    cli._acquire_run_lock()
            finally:
                cli._release_run_lock(lock)

    def test_shared_child_environment_finds_sdk_and_jdk_on_macos(self):
        from osdiff import dashboard, devices

        tools = str(Path("/sdk") / "platform-tools")
        original = {"PATH": os.pathsep.join(["/usr/bin", tools]), "ANDROID_SDK_ROOT": "/sdk"}
        with patch.dict(os.environ, original, clear=True), patch.object(devices.platform, "system", return_value="Darwin"):
            with patch.object(devices, "_run", return_value="/installed-jdk") as probe:
                cli_env = self.cli.appium_env()
                job_env = dashboard._job_env()
            self.assertEqual(dict(os.environ), original)
        probe.assert_called_with(["/usr/libexec/java_home"], timeout=7)
        for env in (cli_env, job_env):
            self.assertEqual(env["ANDROID_HOME"], "/sdk")
            self.assertEqual(env["JAVA_HOME"], "/installed-jdk")
            self.assertEqual(env["PATH"].split(os.pathsep), [tools, "/usr/bin"])

    def test_child_environment_preserves_configured_java_home(self):
        from osdiff import devices

        with patch.dict(os.environ, {"JAVA_HOME": "/configured-jdk"}, clear=True):
            with patch.object(devices.platform, "system", return_value="Darwin"), patch.object(devices, "_run") as probe:
                self.assertEqual(devices.android_tool_env()["JAVA_HOME"], "/configured-jdk")
        probe.assert_not_called()

    def test_xcuitest_inventory_checks_installation_without_optional_tunnel_probes(self):
        cli = self.cli
        response = subprocess.CompletedProcess([], 0, '{"xcuitest":{"installed":true,"version":"12.14.0"}}', "")
        with patch.object(cli, "appium_bin", return_value="appium"), patch.object(cli, "appium_env", return_value={}):
            with patch.object(cli.subprocess, "run", return_value=response) as run:
                self.assertEqual(cli._installed_appium_driver("xcuitest"), (True, "12.14.0"))
                run.assert_called_once_with(
                    ["appium", "driver", "list", "--installed", "--json"],
                    capture_output=True, text=True, timeout=15, env={},
                )
                for stdout in ('{"xcuitest":{"installed":false}}', '{}', 'null', 'invalid json'):
                    with self.subTest(stdout=stdout):
                        response.stdout = stdout
                        self.assertFalse(cli._installed_appium_driver("xcuitest")[0])

    def test_list_real_devices_uses_sdk_adb_without_a_path_entry(self):
        from osdiff import devices, market

        cli = self.cli
        connected = [{"serial": "test-phone", "model": "TestPhone"}, {"serial": "emulator-5554"}]
        with patch.object(devices, "adb_path", return_value="/sdk/platform-tools/adb"):
            with patch.object(market, "list_android_devices", return_value=connected), patch.object(market, "_adb", return_value="0"):
                with patch.object(cli.platform, "system", return_value="Linux"), redirect_stdout(StringIO()) as output:
                    self.assertEqual(cli.list_real_devices_cmd(None), 0)
        self.assertIn("model=TestPhone", output.getvalue())
        self.assertNotIn("emulator-5554", output.getvalue())

    @unittest.skipIf(os.name == "nt", "POSIX permission assertion")
    def test_checkpoint_artifacts_are_owner_only(self):
        class Driver:
            page_source = '<hierarchy/>'
            def save_screenshot(self, path): Image.new("RGB", (10,10), "white").save(path)
            def get_window_size(self): return {"width":10,"height":10}
        with tempfile.TemporaryDirectory() as td:
            crawler._save_checkpoint(Driver(), "android", "cp", "id", [], Path(td), {}, recent_actions=[])
            folder = Path(td)/"auto_crawl"/"cp"
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            self.assertEqual((folder/"source.xml").stat().st_mode & 0o777, 0o600)
            self.assertEqual((folder/"screen.png").stat().st_mode & 0o777, 0o600)

    def test_hardware_connect_keywords_are_blocked(self):
        cfg = {
            "safeMode": True,
            "denyKeywords": [r"\bpair\b", r"\bconnect(?:ion)?\b", r"\bbluetooth\b"],
            "allowKeywords": [r"\bcontinue\b"],
        }
        self.assertIsNotNone(crawler._danger_reason("Connect Bluetooth printer", cfg))
        self.assertIsNotNone(crawler._danger_reason("Continue to Pair", cfg))



if __name__ == "__main__":
    unittest.main()
