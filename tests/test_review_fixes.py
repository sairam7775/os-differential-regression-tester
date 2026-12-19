"""Regression cases for the December review. All device responses are synthetic."""

import hashlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image

from osdiff import compare, crawler, dashboard, design, devices, market, readiness, report_inputs
from osdiff import runner, scenario_file, screen_map

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("review_cli", ROOT / "osdiff.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
ROW = ('<hierarchy><node class="Button" resource-id="row" clickable="true" bounds="[0,0][20,20]">'
       '<node text="{}"/></node></hierarchy>')


class ReviewPolicies(unittest.TestCase):
    def test_nested_controls_and_opaque_ancestors(self):
        for source in (ROW.format("Print"), ROW.format("印刷"), ROW.format("購入"),
                       '<node class="WebView">' + ROW.format("Home") + '</node>',
                       '<node clickable="true" text="Home"/>'):
            with self.subTest(source=source):
                actions, blocked, _ = crawler.discover_actions(source, "android", {})
                self.assertFalse(actions)
                self.assertTrue(blocked)

    def test_live_child_changes_before_click(self):
        action, = crawler.discover_actions(ROW.format("Home"), "android", {})[0]
        driver = Mock(page_source=ROW.format("Print"))
        with patch.object(crawler, "_verified_control") as resolve, self.assertRaises(RuntimeError):
            crawler.execute_action(driver, "android", action, 0)
        resolve.return_value.click.assert_not_called()

    def test_control_state_is_part_of_identity_even_with_custom_config(self):
        keys = {"fingerprintAttributes": ["text"]}
        self.assertNotEqual(crawler.state_fingerprint('<node checked="true"/>', keys),
                            crawler.state_fingerprint('<node checked="false"/>', keys))

    def test_versions_keep_suffix_and_reject_unknown_values(self):
        for value in ("1.0 Release", "1.0 Beta", "null", "unknown"):
            self.assertEqual(market._extract_android_version("versionCode=2\nversionName=" + value),
                             (value if value.startswith("1.") else None, "2"))
        facts = dict(appVersion="null", appBuild="42")
        self.assertFalse(market.validate_market_pair(facts, facts)["sameAppVersionAndBuild"])

    def test_provenance_uses_only_exact_package_and_installer(self):
        fallback = "package:a.app.demo installer=store\npackage:a.app installer=other"
        with patch.object(market, "_adb", side_effect=["Initiating package name: store", fallback]):
            self.assertEqual(market._android_installer("test", "a.app")[0], "other")

    def test_android_hardware_only_fingerprint_change_is_insufficient(self):
        def target(name):
            return dict(actualApiLevel="35", buildFingerprint=f"brand/{name}/phone:15/BUILD/22:user/release-keys")
        with self.assertRaises(cli.VirtualOSIdentityError):
            cli._verify_virtual_os_difference("android", target("regular"), target("fold"))

    def test_sdk_adb_and_qemu_boot_flag(self):
        cfg = json.loads((ROOT / "config/local-config.json").read_text())
        runtime = cli.runtime_for(cfg, "android", "baseline", {"adb": "/sdk/adb", "udid": "stub"})
        self.assertEqual(runtime["adbPath"], "/sdk/adb")
        with patch.object(market, "_adb", side_effect=["", "1"]):
            self.assertTrue(market._android_is_emulator("local-device"))

    def test_iphone_lockdown_metadata_and_personal_name(self):
        driver = Mock(capabilities={"appium:isSimulator": False, "appium:platformVersion": "27"})
        driver.execute_script.side_effect = [
            {"lockdownInfo": {"BuildVersion": "ABC", "ProductType": "iPhone17,3", "ProductVersion": "27"},
             "currentLocale": "ja_JP", "name": "Personal name"},
            {"sample.app": {"CFBundleVersion": "5", "CFBundleShortVersionString": "2.0"}}]
        result = market.ios_market_facts(driver, "test", "sample.app", True)
        self.assertEqual((result["model"], result["osVersion"], result["buildFingerprint"],
                          result["environment"]["locale"]), ("iPhone17,3", "27", "ABC", "ja_JP"))
        self.assertNotIn("Personal name", str(market._sanitized_device({**result, "deviceName": "Personal name"})))

    def test_simulator_reset_failure_and_shutdown_ownership(self):
        runtime = dict(udid="stub", bundleId="sample.app", appPath="sim.app", resetStrategy="ios_simulator_reinstall")
        with patch.object(crawler.shutil, "which", return_value="xcrun"), patch.object(
                crawler.subprocess, "run", return_value=Mock(returncode=1)) as command:
            with self.assertRaisesRegex(RuntimeError, "uninstall"):
                crawler._prepare_path(Mock(), runtime, "ios", {})
            command.assert_called_once()
        with patch.object(devices, "_run") as invoke:
            devices.stop_ios({"udid": "stub", "startedByRun": False})
            invoke.assert_not_called()

    def test_recomputed_digest_cannot_approve_arbitrary_steps_or_wrong_app(self):
        mapping = {"version": 1, "appId": "sample.app", "platform": "android", "screens": [
            {"id": "home", "controls": [], "path": [], "match": {"fingerprint": "one"}}]}
        scenario = screen_map.draft_scenario("demo", mapping)
        scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
        with self.assertRaises(ValueError):
            screen_map.validate_review(scenario, app_id="other.app")
        scenario["steps"].insert(0, {"type": "tap"})
        scenario["review"]["digest"] = screen_map.scenario_digest(scenario)
        with self.assertRaises(ValueError):
            screen_map.validate_review(scenario)

    def test_invalid_explicit_inputs_fail_before_session(self):
        locator = {"strategy": "id", "value": "name"}
        with patch.dict(os.environ, {}, clear=True):
            for step in ({"type": "sleep", "seconds": -1}, {"type": "unknown"},
                         {"type": "tap", "locator": {"ios": locator}},
                         {"type": "wait_for", "timeout": float("nan"), "locator": locator},
                         {"type": "type_text", "text": "${MISSING}", "locator": locator},
                         {"type": "checkpoint", "id": "home", "assertions": [
                             {"type": "enabled", "value": "false", "locator": locator}]}):
                with self.subTest(step=step), self.assertRaises(ValueError):
                    scenario_file.validate_artifact_paths([{"name": "test", "steps": [step]}])
        with patch.object(runner, "_find") as find:
            find.return_value.clear.side_effect = RuntimeError("clear failed")
            with self.assertRaises(RuntimeError):
                runner._execute(Mock(), "android", {"type": "type_text", "locator": locator, "text": "new"})
            find.return_value.send_keys.assert_not_called()

    def test_unready_server_and_device_diagnostics(self):
        for payload in (b"not JSON", b'{}', b'{"value":{"ready":false}}', b'{"value":{"ready":true}}'):
            response = io.BytesIO(payload)
            response.status = 200
            with patch.object(readiness, "urlopen", return_value=response) as request:
                self.assertEqual(cli.appium_ready("http://localhost:4723/wd/hub"), b"true" in payload)
                self.assertEqual(request.call_args.args[0], "http://localhost:4723/wd/hub/status")
        self.assertNotIn("signing", readiness._ios_error("xcodebuild: disconnected", automation=True))
        with patch.object(dashboard.platform, "system", return_value="Darwin"), patch.object(
                dashboard, "_optional_command", return_value="malformed"):
            self.assertEqual(dashboard._ios_inventory()["status"], "incomplete")

    def test_malformed_override_blocks_change(self):
        with patch.object(design, "_wm", return_value="Physical density: 420\nOverride density: ?"):
            with self.assertRaises(RuntimeError):
                design._display_value("test", "density")

    def test_timing_outliers_are_diagnostic(self):
        def state(values):
            return {"assertions": [], "recentActions": [
                {"status": "passed", "type": "tap", "durationSamples": values}]}
        self.assertEqual(compare._behavior(state([1]), state([8]), {})[0]["type"], "timing_observation")
        self.assertFalse(compare._behavior(state([1, 1, 1]), state([1, 1, 99]), {}))


class ReviewIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_round_trip_replays_a_self_loop_once_and_accounts_for_every_capture(self):
        driver = Mock(current_package="sample.app", current_activity=".Root", page_source=ROW.format("Home"))
        driver.get_window_size.return_value = {"width": 20, "height": 20}
        driver.save_screenshot.side_effect = lambda path: Image.new("RGB", (20, 20)).save(path) is None
        runtime = {"appPackage": "sample.app"}
        cfg = {"settleSeconds": 0}
        with patch.object(crawler, "_new_driver", return_value=driver), patch.object(
                crawler, "_prepare_path", return_value=True), patch.object(crawler, "execute_action") as execute:
            graph = crawler.crawl_baseline("", runtime, "android", self.root / "android/baseline", cfg)
            self.assertEqual((graph["distinctStates"], graph["attemptedPaths"]), (1, 2))
            replay = crawler.replay_candidate_graph("", runtime, "android", graph, self.root / "android/candidate", cfg)
            self.assertEqual(execute.call_count, 2)
        self.assertEqual(crawler.coverage_summary(graph, replay)["coverageStatus"], "COMPLETE_WITHIN_POLICY")
        rows = compare.compare_platform(self.root, "android", {}, self.root / "report")
        self.assertEqual([row["comparisonStatus"] for row in rows], ["PASS", "PASS"])

    def test_empty_hierarchy_and_missing_state_identity(self):
        source = self.root / "source.xml"
        source.write_text("<hierarchy><node/></hierarchy>")
        self.assertFalse(compare.hierarchy_result(source, source, {})["valid"])
        (self.root / "state.json").write_text('{"assertions":[],"recentActions":[]}')
        self.assertIsNone(compare._checkpoint_state(self.root, "android", "scenario", "home"))

    def test_mask_denominator_is_identical_in_both_workflows(self):
        a, b = self.root / "a.png", self.root / "b.png"
        Image.new("RGB", (10, 10), "white").save(a)
        Image.new("RGB", (10, 10), "black").save(b)
        region = dict(x=0, y=0, width=10, height=2)
        cfg = {"visualBlurRadius": 0, "ignoreRegions": {"android": [region, region]}}
        for design_mode in (False, True):
            result = compare.visual(a, b, self.root / "diff.png", cfg, "android", design_reference=design_mode)
            self.assertEqual((result["changedPixelRatio"], result["meanDifference"], result["includedPixels"],
                              result["ignoredPixels"], result["changedPixels"]), (1, 1, 80, 20, 80))

    def test_artifact_and_reference_replacement(self):
        path = self.root / "home.png"
        Image.new("RGB", (20, 20)).save(path)
        facts = {"artifactSha256": cli._artifact_digest(path)}
        row = dict(name="Home", capture="stub", png=str(path), size=[20, 20],
                   target=dict(platform="ios", appId="a.app", appBuild="2", appVersion="1", osVersion="27"),
                   referenceDigest=hashlib.sha256(path.read_bytes()).hexdigest())
        _, frames = design.manual_references([row], "rev", "ios", "a.app")
        Image.new("RGB", (20, 20), "white").save(path)
        with self.assertRaises(ValueError):
            cli._verify_artifact(path, facts)
        with self.assertRaisesRegex(ValueError, "changed"):
            design.stage_references(frames, self.root)
        with self.assertRaisesRegex(ValueError, "changed"):
            design.manual_references([row], "rev", "ios", "a.app")

    def test_attachments_decode_escaped_data(self):
        doc, book = self.root / "case.json", self.root / "case.xlsx"
        doc.write_text(r'{"data":"pr\u0069vate"}')
        with ZipFile(book, "w") as archive:
            archive.writestr("xl/sharedStrings.xml", "<si><r><t>pri</t></r><r><t>v&#97;te</t></r></si>")
        bundle = report_inputs.snapshot_inputs([doc, book], self.root / "results.zip", sensitive_values=["private"])
        self.assertEqual((bundle.files, bundle.omitted), ([], 2))

    def test_dashboard_refuses_stale_restore_and_disallowed_skip(self):
        board = dashboard.Dashboard(ROOT, "config/local-config.json")
        with self.assertRaises(ValueError):
            board.restore_screen("stale")
        board.job = {"status": "RUNNING", "mappingInput": {"id": "current", "canSkip": False}}
        stream = board._mapping_input = io.StringIO()
        with self.assertRaises(ValueError):
            board.respond_to_mapping({"promptId": "current", "decision": "skip"})
        self.assertEqual(stream.getvalue(), "")
        board._expire_prompt("current")
        self.assertEqual(stream.getvalue(), "stop\n")

    def test_preparation_in_progress_is_not_expired(self):
        board = dashboard.Dashboard(ROOT, "config/local-config.json")
        board.prepared = {"id": "current"}
        board.capturing = True
        with self.assertRaises(dashboard.ExpiredPreparation):
            board.restore_screen("old")
        with self.assertRaisesRegex(ValueError, "capture is in progress") as caught:
            board.restore_screen("current")
        self.assertNotIsInstance(caught.exception, dashboard.ExpiredPreparation)
        self.assertEqual(board.prepared["id"], "current")

    def test_unsupported_ios_geometry_and_inventory_are_visible(self):
        for x in (None, "-1", "-0.1"):
            self.assertIsNone(crawler._bounds_ios(dict(x=x, y=0, width=20, height=20)))
        with patch.object(dashboard.platform, "system", return_value="Darwin"), patch.object(
                dashboard, "_optional_command", side_effect=['{"devices":{"runtime":null}}', '[]']):
            self.assertEqual(dashboard._ios_inventory()["status"], "incomplete")

    def test_interrupted_viewport_restores_only_verified_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "journal.json"
            state = {"original": {"size": ["800x1200", "720x1100"], "density": ["400", None]},
                     "modified": ["size"], "requested": {"size": "600x900"}}
            with patch.object(design, "_journal", return_value=journal), patch.object(
                    design, "_display_value") as read, patch.object(design, "_wm") as wm:
                journal.write_text(json.dumps(dict(state, modified=["other"])))
                with self.assertRaisesRegex(RuntimeError, "Invalid display recovery"):
                    design.recover_display("test")
                journal.write_text(json.dumps(state))
                read.return_value = ("800x1200", "700x1000")
                with self.assertRaisesRegex(RuntimeError, "outside"):
                    design.recover_display("test")
                wm.assert_not_called()
                self.assertTrue(journal.exists())
                read.side_effect = [("800x1200", "600x900"), ("400", None),
                                    ("800x1200", "720x1100"), ("400", None)]
                design.recover_display("test")
                wm.assert_called_once_with("test", "size", "720x1100")
                self.assertFalse(journal.exists())

    def test_owned_appium_startup_failure_reaps_and_removes_log(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, "appium_ready", return_value=False), patch.object(
                cli, "appium_bin", return_value="appium"), patch.object(cli, "appium_env", return_value={}), patch.object(
                cli.subprocess, "Popen") as start:
            with self.assertRaises(RuntimeError):
                cli.start_appium({"appium": {"startupTimeoutSeconds": 0}}, tmp)
            start.return_value.terminate.assert_called_once()
            start.return_value.wait.assert_called_once()
            self.assertFalse((Path(tmp) / "appium.log").exists())
            start.side_effect = OSError("missing")
            with self.assertRaises(OSError):
                cli.start_appium({}, tmp)
            self.assertTrue(start.call_args.kwargs["stdout"].closed)
            self.assertFalse((Path(tmp) / "appium.log").exists())

    def test_unverified_android_devices_are_not_listed_as_physical(self):
        diagnostics = []
        listing = "List of devices attached\na offline\nb unauthorized\nc device"
        with patch.object(market, "_run", return_value=listing):
            self.assertEqual(market.list_android_devices(diagnostics), [{"serial": "c"}])
        self.assertEqual(len(diagnostics), 2)
        with patch.object(market, "_adb", return_value="unreadable"), self.assertRaises(ValueError):
            market._android_is_emulator("test")

    def test_stateful_mixed_viewports_are_blocked_before_launch(self):
        args = Mock(app_id="example.app", device="test", config=str(ROOT / "config/local-config.json"),
                    platform="android", manual_batch=False, viewport="match", density=None,
                    current_screen=False, approved_map=None, scenario=["procedure.json"], design_manifest=None,
                    design_folder="fixtures", reference_png=None, screen_name=None, ignore_top=0, ignore_bottom=0)
        scenarios = [{"name": "journey", "steps": [{"type": "tap"}, {"type": "checkpoint", "id": "first"},
                                                  {"type": "checkpoint", "id": "second"}]}]
        frames = {("journey", "first"): {"screenshotSize": (300, 500)},
                  ("journey", "second"): {"screenshotSize": (320, 520)}}
        with patch("osdiff.installed.load_scenarios", return_value=scenarios), patch.object(
                design, "folder_references", return_value=("revision", frames, [])), patch.object(
                cli, "_test_run") as launch, self.assertRaisesRegex(ValueError, "Split this procedure"):
            cli.compare_design_cmd(args)
        launch.assert_not_called()

    def test_report_opt_out_never_snapshots_inputs(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, "TOOL_ROOT", Path(tmp)), patch.object(
                cli, "_publish_dashboard"), patch.object(cli, "snapshot_inputs") as snapshot:
            cfg = {"artifactPrivacy": {"attachOriginalInputs": False}}
            with cli._test_run(cfg, "-design", {}, input_paths=["example.xlsx"], needs_appium=False) as result:
                self.assertIsNone(result[2])
            snapshot.assert_not_called()

    def test_safe_taps_require_a_stable_navigation_purpose(self):
        for source in [ROW.format("OK"), ROW.format("Delete"), ROW.format("接続"), ROW.format("確認"),
                       ROW.format("Help").replace('class="Button"', 'class="Switch"'),
                       ROW.format("Settings").replace('text="Settings"', 'text="Settings" checkable="true"')]:
            actions, blocked, _ = crawler.discover_actions(source, "android", {})
            self.assertEqual(actions, [])
            self.assertTrue(blocked)
        action, = crawler.discover_actions(ROW.format("Home"), "android", {})[0]
        with patch.object(crawler, "_verified_control") as resolve, self.assertRaises(RuntimeError):
            crawler.execute_action(Mock(page_source=ROW.format("Help")), "android", action, 0)
        resolve.return_value.click.assert_not_called()
