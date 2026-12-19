"""Verify readiness diagnoses independently of live signing and store accounts."""

import json
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch, Mock

from osdiff import readiness


class ReadinessTests(unittest.TestCase):
    def args(self, system):
        return Namespace(platform=system, mode="compare-installed", device="private-id",
                         app_id=["com.example.app"])

    def check(self, args, start):
        return readiness.check(args, {}, resolve_path=Mock(), start_appium=start,
                               stop_appium=Mock(), driver_check=Mock())

    def test_ios_signing_failure_is_reported_before_appium(self):
        native = [
            (True, {"apps": [{"bundleIdentifier": "com.example.app"}]}, ""),
            (False, {}, "Unable to launch private-id because it has an invalid code signature."),
        ]
        start = Mock()
        with (
            patch.object(readiness.platform, "system", return_value="Darwin"),
            patch.object(readiness, "_simulators", return_value={}),
            patch.object(readiness, "_xcode", side_effect=native),
            patch.object(readiness, "emit") as emit,
        ):
            self.assertEqual(self.check(self.args("ios"), start), 1)
        start.assert_not_called()
        status, label, message = emit.call_args.args
        self.assertEqual(status, "BLOCKED")
        self.assertIn("App launch", label)
        self.assertIn("signing", message)
        self.assertNotIn("private-id", message)

    def test_ios_launch_puts_devicectl_options_before_the_bundle_id(self):
        app = "com.example.app"

        def command(argv):
            if argv[3:5] == ["info", "apps"]:
                self.assertIn("--include-default-apps", argv)
                result = Path(argv[argv.index("--json-output") + 1])
                result.write_text(json.dumps({"result": {"apps": [{"bundleIdentifier": app}]}}),
                                  encoding="utf-8")
            else:
                self.assertEqual(argv[:7], [
                    "xcrun", "devicectl", "device", "process", "launch", "--device", "private-id",
                ])
                self.assertEqual(argv[7:11], ["--quiet", "--timeout", "15", "--json-output"])
                self.assertEqual(argv[12:], [app])
            return True, "", ""

        with patch.object(readiness, "_command", side_effect=command) as run, patch.object(readiness, "emit") as emit:
            readiness._ios_apps("Selected device", "private-id", [app], None, False)
        self.assertEqual(run.call_count, 2)
        emit.assert_any_call("PASS", "Selected device · App launch", f"{app} opened on the iPhone.")

    def test_missing_android_app_stops_before_launch_and_appium(self):
        start = Mock()
        with (
            patch.object(readiness.devices, "adb_path", return_value="adb"),
            patch.object(readiness, "_command", side_effect=[(True, "device", ""), (False, "", "")]) as command,
            patch.object(readiness, "emit") as emit,
        ):
            self.assertEqual(self.check(self.args("android"), start), 1)
        self.assertEqual(command.call_count, 2)
        start.assert_not_called()
        status, label, message = emit.call_args.args
        self.assertEqual(status, "BLOCKED")
        self.assertIn("Installation", label)
        self.assertIn("sign in if prompted", message)

    def test_ios_appium_error_is_distinct_from_native_launch(self):
        from appium import webdriver

        native = [(True, {"apps": [{"bundleIdentifier": "com.example.app"}]}, ""), (True, {}, "")]
        with (
            patch.object(readiness.platform, "system", return_value="Darwin"),
            patch.object(readiness, "_simulators", return_value={}),
            patch.object(readiness, "_xcode", side_effect=native),
            patch.object(readiness, "_server_ready", return_value=True),
            patch.object(webdriver, "Remote", side_effect=RuntimeError("xcodebuild failed to sign WebDriverAgent")),
            patch.object(readiness, "emit") as emit,
        ):
            self.assertEqual(self.check(self.args("ios"), Mock(return_value={})), 1)
        self.assertTrue(any(call.args[:2] == ("PASS", "Selected device · App launch") for call in emit.call_args_list))
        status, label, message = emit.call_args.args
        self.assertEqual(status, "BLOCKED")
        self.assertIn("Appium session", label)
        self.assertIn("WebDriverAgent", message)

    def test_android_launch_uses_the_resolved_launcher_alias(self):
        alias = "com.example.app/.activities.SplashActivity.Green"
        response = [(True, "device", ""), (True, "package:/data/app/base.apk", ""),
                    (True, "priority=0\n" + alias, ""), (True, "Status: ok", "")]
        with (
            patch.object(readiness.devices, "adb_path", return_value="adb"),
            patch.object(readiness, "_command", side_effect=response) as command,
            patch.object(readiness, "emit"),
        ):
            readiness._android_apps("Selected device", "test-device", ["com.example.app"])
        self.assertEqual(command.call_args.args[0][-3:], ["-W", "-n", alias])
