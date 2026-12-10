"""Exercise the installed-app CLI with synthetic screenshots and a fake Appium session."""

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import ANY, patch

from PIL import Image

from osdiff import installed

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "com.example.baseline"
CANDIDATE = "com.example.candidate"
DEVICE = "private-test-device-id"


class FakeSession:
    capabilities = {"platformVersion": "16.0"}

    def __init__(self):
        self.installed = {BASELINE, CANDIDATE}
        self.events = []
        self.foreground = None
        self.changed = False
        self.changed_label = False
        self.assertion_failure = None
        self.switch_after_screenshot = None

    def is_app_installed(self, app_id):
        self.events.append(("check", app_id))
        return app_id in self.installed

    def activate_app(self, app_id):
        self.events.append(("launch", app_id))
        self.foreground = app_id

    def execute_script(self, command, payload):
        if command != "mobile: launchApp":
            raise AssertionError(command)
        self.activate_app(payload["bundleId"])

    def query_app_state(self, app_id):
        return 4 if self.foreground == app_id else 1

    def terminate_app(self, app_id):
        self.events.append(("stop", app_id))
        self.foreground = None
        return True

    def find_element(self, by, value):
        self.events.append(("find", value))
        if self.foreground == self.assertion_failure:
            raise RuntimeError(f"Could not find element on {DEVICE}")
        return self

    def save_screenshot(self, path):
        color = "black" if self.changed and self.foreground == CANDIDATE else "white"
        Image.new("RGB", (12, 12), color).save(path)
        if self.foreground == self.switch_after_screenshot:
            self.foreground = None
        return True

    @property
    def page_source(self):
        label = "Settings" if self.changed_label and self.foreground == CANDIDATE else "Home"
        return f'<hierarchy><node resource-id="{self.foreground}:id/home" text="{label}"/></hierarchy>'

    def get_window_size(self):
        return {"width": 12, "height": 12}

    def quit(self):
        self.events.append(("quit", None))


class InstalledComparisonTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("installed_cli_test", ROOT / "osdiff.py")
        self.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.cli)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scenario = self.root / "scenario.json"
        self.scenario.write_text(json.dumps({
            "name": "home_flow",
            "steps": [{
                "type": "checkpoint",
                "id": "home",
                "settleSeconds": 0,
                "assertions": [{
                    "type": "element_present",
                    "locator": {"strategy": "id", "value": "${APP_ID}:id/home"},
                    "timeout": 0,
                }],
            }],
        }), encoding="utf-8")
        self.driver = FakeSession()

    def run_cli(self, platform="android", candidate=CANDIDATE):
        argv = [
            "osdiff", "--config", str(ROOT / "config" / "local-config.json"),
            "compare-installed", "--platform", platform, "--device", DEVICE,
            "--baseline-app-id", BASELINE, "--candidate-app-id", candidate,
            "--scenario", str(self.scenario),
        ]
        with (
            patch.object(self.cli, "TOOL_ROOT", self.root),
            patch.object(sys, "argv", argv),
            patch.object(self.cli, "start_appium") as start,
            patch.object(self.cli, "stop_appium") as stop,
            patch.object(installed.webdriver, "Remote", return_value=self.driver) as remote,
            patch.object(installed, "installed_details", return_value=(
                {"model": "Test device"}, {BASELINE: {"appVersion": "1.0", "appBuild": "1"}},
            )),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            status = self.cli.main()
        if start.called:
            stop.assert_called_once_with(start.return_value, ANY)
        return status, remote

    def test_same_session_uses_each_app_and_writes_scoped_report(self):
        status, remote = self.run_cli()
        self.assertEqual(status, 0)
        remote.assert_called_once()
        options = remote.call_args.kwargs["options"]
        self.assertEqual(options.udid, DEVICE)
        self.assertTrue(options.no_reset)
        self.assertIsNone(getattr(options, "app", None))
        self.assertIsNone(getattr(options, "app_package", None))
        self.assertEqual(self.driver.events, [
            ("check", BASELINE), ("check", CANDIDATE),
            ("launch", BASELINE), ("find", f"{BASELINE}:id/home"), ("stop", BASELINE),
            ("launch", CANDIDATE), ("find", f"{CANDIDATE}:id/home"), ("stop", CANDIDATE),
            ("quit", None),
        ])
        report = next(self.root.glob("runs/*/report"))
        summary_text = (report / "summary.json").read_text(encoding="utf-8")
        summary = json.loads(summary_text)
        self.assertEqual(summary["overallStatus"], "PASS")
        self.assertEqual(summary["installedApps"]["candidateAppId"], CANDIDATE)
        self.assertEqual(summary["installedApps"]["appDetails"]["baseline"]["appVersion"], "1.0")
        pdf = Path(summary["pdfReport"])
        self.assertEqual(pdf, report.resolve() / "test-details.pdf")
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /Image", pdf.read_bytes())
        self.assertNotIn(DEVICE, summary_text)
        html = (report / "index.html").read_text(encoding="utf-8")
        self.assertIn("Same-Device App Comparison", html)
        self.assertIn(BASELINE, html)
        self.assertIn(CANDIDATE, html)
        self.assertIn("href='test-details.pdf'", html)
        self.assertNotIn("Old stable OS", html)

    def test_ios_launches_both_apps_and_reports_visual_regression(self):
        self.driver.changed = True
        status, remote = self.run_cli(platform="ios")
        self.assertEqual(status, 2)
        remote.assert_called_once()
        self.assertEqual(
            [app_id for kind, app_id in self.driver.events if kind == "launch"],
            [BASELINE, CANDIDATE],
        )

    def test_root_dashboard_opens_the_latest_published_report(self):
        self.assertEqual(self.run_cli()[0], 0)
        path = self.root / "latest-report.html"
        previous = path.read_text(encoding="utf-8")
        self.driver.changed = True
        self.assertEqual(self.run_cli()[0], 2)
        latest = sorted(self.root.glob("runs/*/report/index.html"))[-1]
        updated = path.read_text(encoding="utf-8")
        self.assertNotEqual(updated, previous)
        self.assertIn(f'href="{latest.relative_to(self.root).as_posix()}"', updated)

    def test_failed_baseline_assertion_invalidates_report_and_redacts_device_id(self):
        self.driver.assertion_failure = BASELINE
        status, _ = self.run_cli()
        self.assertEqual(status, 3)
        state = next(self.root.glob("runs/*/android/baseline/home_flow/home/state.json"))
        evidence = state.read_text(encoding="utf-8")
        self.assertFalse(json.loads(evidence)["assertions"][0]["passed"])
        self.assertNotIn(DEVICE, evidence)

    def test_rejects_checkpoint_if_target_loses_foreground(self):
        self.driver.switch_after_screenshot = BASELINE
        status, _ = self.run_cli()
        self.assertEqual(status, 3)
        self.assertFalse(list(self.root.glob("runs/*/android/baseline/*/*/state.json")))

    def test_failed_termination_cannot_pass_a_relaunch_scenario(self):
        scenario = json.loads(self.scenario.read_text())
        scenario["steps"][:0] = [
            {"type": step, "appId": "${APP_ID}"} for step in ("terminate_app", "activate_app")
        ]
        self.scenario.write_text(json.dumps(scenario))
        terminate = self.driver.terminate_app
        failures = []

        def stop(app_id):
            if app_id == CANDIDATE and not failures:
                failures.append(app_id)
                return False
            return terminate(app_id)

        with patch.object(self.driver, "terminate_app", side_effect=stop):
            self.assertEqual(self.run_cli()[0], 2)
        candidate, = json.loads(next(self.root.glob("runs/*/android/candidate/run-summary.json")).read_text())
        self.assertEqual([(row["type"], row["status"]) for row in candidate["actions"]], [("terminate_app", "failed")])

    def test_reports_existing_comparison_after_quit_fails(self):
        self.driver.changed = True
        with patch.object(self.driver, "quit", side_effect=OSError(DEVICE)):
            self.assertEqual(self.run_cli()[0], 3)
        report = next(self.root.glob("runs/*/report"))
        summary = json.loads((report / "summary.json").read_text())
        rows = json.loads((report / "comparison.json").read_text())
        finding = next(row for row in rows if row["checkpoint"] == "home")
        self.assertEqual(summary["overallStatus"], "INVALID")
        self.assertEqual(finding["comparisonStatus"], "FAIL")
        self.assertTrue((report / finding["images"]["comparison"]).is_file())
        self.assertIn(["appium_session_cleanup_failed: OSError"], [row["reasons"] for row in rows])
        self.assertNotIn(DEVICE, (report / "comparison.json").read_text())
        self.assertIn(b"/Subtype /Image", (report / "test-details.pdf").read_bytes())

    def test_bad_candidate_capture_preserves_baseline_image_and_marks_evidence_invalid(self):
        save = self.driver.save_screenshot

        def corrupt(path):
            if self.driver.foreground == CANDIDATE:
                Path(path).write_bytes(b"invalid image")
                return True
            return save(path)

        with patch.object(self.driver, "save_screenshot", side_effect=corrupt):
            self.assertEqual(self.run_cli()[0], 3)
        report = next(self.root.glob("runs/*/report"))
        rows = json.loads((report / "comparison.json").read_text())
        checkpoint = next(row for row in rows if row["checkpoint"] == "home")
        self.assertEqual(checkpoint["comparisonStatus"], "INVALID")
        self.assertIn("candidate_evidence_unavailable", checkpoint["reasons"])
        self.assertTrue((report / checkpoint["images"]["baseline"]).is_file())
        self.assertNotIn("candidate", checkpoint["images"])
        self.assertIn(checkpoint["images"]["baseline"], (report / "index.html").read_text())
        self.assertIn(b"/Subtype /Image", (report / "test-details.pdf").read_bytes())

    def test_detects_native_text_change_with_identical_screenshots(self):
        self.driver.changed_label = True
        status, _ = self.run_cli()
        self.assertEqual(status, 0)
        comparison = next(self.root.glob("runs/*/report/comparison.json"))
        result, = json.loads(comparison.read_text(encoding="utf-8"))
        self.assertEqual(result["comparisonStatus"], "REVIEW")
        self.assertEqual(result["visual"]["changedPixelRatio"], 0)
        self.assertGreater(result["hierarchyChangeRatio"], 0)

    def test_missing_install_does_not_launch_either_app(self):
        self.driver.installed.remove(CANDIDATE)
        status, _ = self.run_cli()
        self.assertEqual(status, 1)
        self.assertEqual(self.driver.events, [("check", BASELINE), ("check", CANDIDATE), ("quit", None)])
        report = next(self.root.glob("runs/*/report"))
        summary = json.loads((report / "summary.json").read_text())
        self.assertEqual(summary["overallStatus"], "INVALID")
        self.assertTrue(Path(summary["pdfReport"]).read_bytes().startswith(b"%PDF-"))

    def test_rejects_same_app_and_releases_lock_for_next_run(self):
        status, remote = self.run_cli(candidate=BASELINE)
        self.assertEqual(status, 1)
        remote.assert_not_called()
        status, remote = self.run_cli()
        self.assertEqual(status, 0)
        remote.assert_called_once()

    def test_rejects_scenario_without_applicable_checkpoint(self):
        self.scenario.write_text(json.dumps({
            "name": "home_flow",
            "steps": [{"type": "checkpoint", "id": "home", "platforms": ["ios"]}],
        }), encoding="utf-8")
        status, remote = self.run_cli()
        self.assertEqual(status, 1)
        remote.assert_not_called()


if __name__ == "__main__":
    unittest.main()
