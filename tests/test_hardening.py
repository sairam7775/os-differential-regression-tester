"""Synthetic crawler, report, and infrastructure regression checks.

Pillow is required for image fixtures. No physical devices are exercised.
"""

import json
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from osdiff import crawler
from osdiff.compare import compare_platform, write_report


class CrawlerHardeningTests(unittest.TestCase):
    def test_deny_keyword_wins_over_continue(self):
        cfg = {"denyKeywords": [r"\bpay\b", r"\bprint\b"], "allowKeywords": [r"\bcontinue\b"]}
        self.assertIsNotNone(crawler._danger_reason("Continue to Pay", cfg))
        self.assertIsNotNone(crawler._danger_reason("Continue to Print", cfg))

    def test_action_truncation_is_recorded(self):
        xml = '''<hierarchy>
          <node class="android.widget.Button" text="A" clickable="true" bounds="[0,0][10,10]"/>
          <node class="android.widget.Button" text="B" clickable="true" bounds="[10,0][20,10]"/>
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
        driver = Mock()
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
            patch.object(crawler, "_foreground_context", return_value={}),
            patch.object(crawler, "_save_checkpoint"),
        ):
            result = crawler.replay_candidate_graph("fake", {}, "android", graph, Path(directory), {"settleSeconds": 0})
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
            page_source = '<hierarchy><node text="secret@example.com"/></hierarchy>'
            def save_screenshot(self, path): Image.new("RGB", (10, 10), "white").save(path)
            def get_window_size(self): return {"width": 10, "height": 10}
        trace = [{"status": "passed", "durationSeconds": 1.2, "action": {"kind": "tap"}}]
        with tempfile.TemporaryDirectory() as td:
            crawler._save_checkpoint(
                Driver(), "android", "cp", "abc", [], Path(td),
                {"sensitiveValues": ["secret@example.com"]}, recent_actions=trace,
            )
            state = json.loads((Path(td)/"auto_crawl"/"cp"/"state.json").read_text())
            source = (Path(td)/"auto_crawl"/"cp"/"source.xml").read_text()
            self.assertEqual(state["recentActions"], trace)
            self.assertNotIn("secret@example.com", source)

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
                    "recentActions":[{"status":"passed","durationSeconds":duration}], "assertions":[]
                }))
            results = compare_platform(root, "android", cfg, root/"report")
            cp = next(x for x in results if x["checkpoint"] == "home")
            self.assertIn("performance_regression", cp["reasons"])
            self.assertEqual(cp["comparisonStatus"], "REVIEW")


class ReportHardeningTests(unittest.TestCase):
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
                (base/"auto_crawl"/"home"/"state.json").write_text(json.dumps({"recentActions":[],"assertions":[]}))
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
            with patch.object(market, "list_android_devices", return_value=connected):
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
