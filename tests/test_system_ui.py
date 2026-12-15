import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from PIL import Image
from selenium.common.exceptions import TimeoutException

from osdiff import compare, runner
from osdiff.system_ui import SystemUI, SystemUIBlocked, validate_scenario


def locator(value):
    return {"strategy": "id", "value": value}


class ImmediateWait:
    def __init__(self, driver, *_args, **_kwargs):
        self.driver = driver

    def until(self, condition):
        result = condition(self.driver)
        if not result:
            raise TimeoutException()
        return result


class SystemUITests(unittest.TestCase):
    def setUp(self):
        self.driver = Mock()
        self.driver.current_package = "com.android.documentsui"
        self.driver.query_app_state.return_value = 4
        self.marker = self.element(self.driver.current_package)
        self.file = self.element(self.driver.current_package)
        self.surface = {"kind": "file_picker", "owner": self.driver.current_package, "marker": locator("files")}
        self.tap = {"type": "system_tap", "system": self.surface, "locator": locator("osdiff.txt")}
        self.driver.find_elements.side_effect = lambda _strategy, value: {
            "files": [self.marker], "osdiff.txt": [self.file], "preview": [self.element("test.app")],
        }[value]
        self.wait = patch("osdiff.system_ui.WebDriverWait", ImmediateWait)
        self.wait.start()
        self.addCleanup(self.wait.stop)

    @staticmethod
    def element(package):
        element = Mock()
        element.is_displayed.return_value = True
        element.is_enabled.return_value = True
        element.get_attribute.return_value = package
        return element

    def test_system_checkpoint_tap_and_return(self):
        self.file.click.side_effect = lambda: setattr(self.driver, "current_package", "test.app")
        type(self.driver).page_source = PropertyMock(side_effect=AssertionError("Private OS hierarchy was read"))
        self.driver.save_screenshot.side_effect = lambda path: Image.new("RGB", (10, 10)).save(path) is None
        self.driver.get_window_size.return_value = {"width": 10, "height": 10}
        scenario = {"name": "picker", "steps": [
            {"type": "checkpoint", "id": "system_picker", "system": self.surface}, self.tap,
            {"type": "return_to_app", "locator": locator("preview")},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            result = runner.run_scenario("", {"udid": "test-only", "appPackage": "test.app"},
                                         "android", scenario, Path(folder), session=self.driver)
            self.assertEqual(result["status"], "passed", result)
            self.assertTrue((Path(folder) / "picker/system_picker/screen.png").is_file())
            self.assertEqual((Path(folder) / "picker/system_picker/source.xml").read_text(),
                             '<system-ui kind="file_picker" />')
        self.file.click.assert_called_once()

    def test_wrong_owner_or_wrong_element_never_taps(self):
        adapter = SystemUI(self.driver, "android", "test.app", runner._loc)
        self.driver.current_package = "other.app"
        with self.assertRaises(SystemUIBlocked):
            adapter.execute(self.tap)
        self.driver.current_package = self.surface["owner"]
        self.file.get_attribute.return_value = "other.app"
        with self.assertRaises(SystemUIBlocked):
            adapter.execute(self.tap)
        self.file.click.assert_not_called()

    def test_missing_return_leaves_failed_scenario(self):
        scenario = {"name": "picker", "steps": [self.tap]}
        with tempfile.TemporaryDirectory() as folder:
            result = runner.run_scenario("", {"udid": "test-only", "appPackage": "test.app"},
                                         "android", scenario, Path(folder), session=self.driver)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["blockedSystemUI"])
        self.assertIn("ended before returning", result["error"])

    def test_report_marks_candidate_system_ui_block_as_invalid(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for role, evidence in (("baseline", {"status": "passed"}),
                                   ("candidate", {"status": "failed", "blockedSystemUI": True})):
                run = root / "android" / role / "run-summary.json"
                run.parent.mkdir(parents=True)
                run.write_text(json.dumps([{"scenario": "picker", **evidence}]))
            result, = compare._execution_results(root, "android")
        self.assertEqual(result["comparisonStatus"], "INVALID")
        self.assertEqual(result["reasons"], ["candidate_system_ui_blocked"])

    def test_matching_verified_system_checkpoints_can_pass(self):
        self.file.click.side_effect = lambda: setattr(self.driver, "current_package", "test.app")
        self.driver.save_screenshot.side_effect = lambda path: Image.new("RGB", (10, 10)).save(path) is None
        self.driver.get_window_size.return_value = {"width": 10, "height": 10}
        scenario = {"name": "picker", "steps": [
            {"type": "checkpoint", "id": "files", "system": self.surface, "settleSeconds": 0},
            self.tap, {"type": "return_to_app", "locator": locator("preview")},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for role in ("baseline", "candidate"):
                self.driver.current_package = self.surface["owner"]
                out = root / "android" / role
                result = runner.run_scenario("", {"udid": "fixture", "appPackage": "test.app"},
                                             "android", scenario, out, session=self.driver)
                self.assertEqual(result["status"], "passed", result)
                (out / "run-summary.json").write_text(json.dumps([result]))
            report = root / "report"
            row, = compare.compare_platform(root, "android", {}, report)
            self.assertEqual(row["comparisonStatus"], "PASS")
            (out / "picker/files/source.xml").write_text('<system-ui kind="permission"/>')
            row, = compare.compare_platform(root, "android", {}, report)
            self.assertEqual(row["comparisonStatus"], "INVALID")

    def test_ios_alert_requires_exact_prompt_and_button(self):
        self.driver.switch_to.alert = SimpleNamespace(text="Expected camera request")
        self.driver.execute_script.side_effect = lambda method, _args: (
            {"bundleId": "com.apple.springboard"} if method.endswith("activeAppInfo") else ["Don’t Allow", "Allow"])
        adapter = SystemUI(self.driver, "ios", "test.app", runner._loc)
        step = {"type": "system_alert", "system": {"kind": "permission", "owner": "com.apple.springboard"},
                "alertText": "Unexpected camera request", "buttonLabel": "Allow", "response": "accept"}
        with self.assertRaises(SystemUIBlocked):
            adapter.execute(step)
        self.driver.execute_script.assert_called_with("mobile: activeAppInfo", {})
        adapter.execute({**step, "alertText": "Expected camera request"})
        self.driver.execute_script.assert_called_with("mobile: alert", {"action": "accept", "buttonLabel": "Allow"})

    def test_validation_disallows_continuing_and_needs_a_screen_marker(self):
        for step in ({**self.tap, "continueOnFailure": True},
                     {**self.tap, "system": {**self.surface, "marker": None}}):
            with self.subTest(step=step), self.assertRaisesRegex(ValueError, "System UI step 1"):
                validate_scenario({"steps": [step]})
