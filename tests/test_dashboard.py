"""Exercise the local dashboard contract without contacting devices or a store."""

import json
import importlib.util
import io
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from PIL import Image

from osdiff import dashboard, screen_map


ROOT = Path(__file__).resolve().parents[1]
AVAILABLE = {
    "android": {
        "supported": True,
        "virtualTools": True,
        "images": [
            {"version": api, "tag": "google_apis", "abi": "arm64-v8a"} for api in ("35", "36")
        ],
        "devices": [{"id": "test-a", "virtual": False}, {"id": "test-b", "virtual": False}],
    },
    "ios": {
        "supported": True,
        "profiles": ["iPhone 16"],
        "versions": ["18.0", "26.5"],
        "devices": [{"id": "test-sim", "virtual": True}],
    },
}


class DashboardTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.cfg = json.loads((ROOT / "config" / "local-config.json").read_text())
        (self.root / "config.json").write_text(json.dumps(self.cfg))
        (self.root / "flow.json").write_text(json.dumps({
            "name": "flow", "steps": [{"type": "checkpoint", "id": "home"}],
        }))
        (self.root / "sample.apk").touch()
        (self.root / "Sample.app").mkdir()

    def test_android_inventory_reports_unusable_connections_without_ids(self):
        with (
            patch.object(dashboard.devices, "adb_path", return_value="adb"),
            patch.object(dashboard, "_ios_inventory", return_value=AVAILABLE["ios"]),
            patch.object(dashboard, "_optional_command", side_effect=[
                "List of devices attached\nprivate-offline\toffline\nprivate-unauthorized\tunauthorized\nready\tdevice",
                "[ro.product.model]: [Test phone]",
            ]) as command,
        ):
            android = dashboard.inventory(self.root)["android"]
        self.assertEqual(android["connectionIssues"], {"offline": 1, "unauthorized": 1})
        self.assertEqual([device["id"] for device in android["devices"]], ["ready"])
        self.assertNotIn("private-", json.dumps(android))
        command.assert_called_with(["adb", "-s", "ready", "shell", "getprop"])

    def test_design_job_uses_one_installed_app_and_a_local_manifest(self):
        Image.new("RGB", (40, 80), "white").save(self.root / "home.png")
        (self.root / "design.json").write_text(json.dumps({
            "version": 1, "revision": "Approved v1",
            "frames": [{"scenario": "flow", "checkpoint": "home", "frame": "Home", "png": "home.png"}],
        }))
        spec = {"mode": "compare-design", "platform": "android", "device": "test-a",
                "baselineAppId": "example.app", "scenarios": ["flow.json"], "designManifest": "design.json"}
        _, args, identifiers = dashboard.build_job(spec, AVAILABLE, self.cfg, self.root)
        self.assertEqual(args, ["compare-design", "--platform", "android", "--scenario", str((self.root / "flow.json").resolve()),
                                "--device", "test-a", "--app-id", "example.app", "--design-manifest",
                                str((self.root / "design.json").resolve())])
        self.assertEqual(identifiers, ["test-a"])
        self.assertEqual(dashboard.build_readiness_job(spec, AVAILABLE, self.cfg, self.root)[0],
                         ["check-readiness", "--mode", "compare-design", "--platform", "android",
                          "--device", "test-a", "--app-id", "example.app"])

    def test_local_picker_keeps_file_locations_and_handles_cancel(self):
        picker = dashboard.file_picker
        with tempfile.TemporaryDirectory() as outside, patch.object(picker.subprocess, "run") as dialog:
            workbook = Path(outside) / "My scenario.xlsx"
            workbook.touch()
            first = str(self.root / "flow.json")
            dialog.return_value.stdout = json.dumps([first, str(workbook), first])
            self.assertEqual(picker.choose_paths("scenarios", self.root), ["flow.json", str(workbook)])
            dialog.return_value.stdout = "[]"
            self.assertEqual(picker.choose_paths("scenarios", self.root), [])
            dialog.return_value.stdout = json.dumps([outside])
            self.assertEqual(picker.choose_paths("folder", self.root), [outside])
            dialog.return_value.stdout = json.dumps([first])
            with self.assertRaisesRegex(ValueError, "png"):
                picker.choose_paths("png", self.root)
            with self.assertRaisesRegex(ValueError, "supported input"):
                picker.choose_paths("other", self.root)
            self.assertEqual(dialog.call_count, 4)

    def test_current_screen_design_job_bypasses_launching_readiness(self):
        Image.new("RGB", (40, 80), "white").save(self.root / "home.png")
        spec = {"mode": "compare-design", "platform": "android", "device": "test-a",
                "baselineAppId": "example.app", "designNavigation": "current",
                "designScreenName": "Home", "designPng": "home.png", "designRevision": "Mock v1"}
        board = dashboard.Dashboard(self.root, Path("config.json"))
        with patch.object(dashboard, "inventory", return_value=AVAILABLE), patch.object(board, "_begin") as begin:
            board.start(spec)
        _, phase, _, _, (_, command, readiness, _) = begin.call_args.args
        self.assertEqual(phase, "comparison")
        self.assertIn("--current-screen", command)
        self.assertNotIn("--scenario", command)
        self.assertIsNone(readiness)

    def test_design_job_accepts_a_folder_and_json_checkpoints(self):
        directory = self.root / "exports"
        directory.mkdir()
        Image.new("RGB", (40, 80), "white").save(directory / "home.png")
        spec = {"mode": "compare-design", "platform": "android", "device": "test-a",
                "baselineAppId": "example.app", "scenarios": ["flow.json"], "designFolder": "exports"}
        _, args, _ = dashboard.build_job(spec, AVAILABLE, self.cfg, self.root)
        self.assertEqual(args[args.index("--design-folder") + 1], str(directory.resolve()))

    def test_virtual_run_is_bound_to_installed_os_images(self):
        base = {
            "mode": "run", "platform": "android", "scenarios": ["flow.json"],
            "baselineOS": "35", "candidateOS": "36", "appPath": "sample.apk",
            "imageTag": "google_apis", "abi": "arm64-v8a",
        }
        cfg, args, _ = dashboard.build_job(base, AVAILABLE, self.cfg, self.root)
        self.assertTrue(cfg["android"]["localOnly"])
        self.assertTrue(cfg["android"]["strictScenarioEvidence"])
        self.assertEqual(cfg["android"]["baseline"]["apiLevel"], "35")
        self.assertEqual(cfg["android"]["candidate"]["apiLevel"], "36")
        self.assertEqual(args[:3], ["run", "--platform", "android"])
        self.assertNotEqual(cfg["android"], self.cfg["android"])
        with self.assertRaisesRegex(ValueError, "locally installed"):
            dashboard.build_job({**base, "candidateOS": "99"}, AVAILABLE, self.cfg, self.root)

    def test_installed_android_image_skips_sdkmanager(self):
        from osdiff import devices

        with (
            patch.object(devices, "android_system_images", return_value=AVAILABLE["android"]["images"]),
            patch.object(devices, "sdk_tool", side_effect=lambda tool: tool if tool == "avdmanager" else None),
            patch.object(devices, "emulator_path", return_value="emulator"),
            patch.object(devices, "adb_path", return_value="adb"),
            patch.object(devices, "_run") as command,
            patch.object(devices, "_delete_avd"),
            patch.object(devices, "_create_avd", side_effect=RuntimeError("AVD setup reached")),
        ):
            with self.assertRaisesRegex(RuntimeError, "AVD setup reached"):
                devices.prepare_android("35", "test-avd", abi="arm64-v8a", local_only=True)
            command.assert_not_called()

    def test_selects_ios_runtime_and_two_preinstalled_app_ids(self):
        spec = {
            "mode": "run", "platform": "ios", "scenarios": ["flow.json"],
            "baselineOS": "18.0", "candidateOS": "26.5", "appPath": "Sample.app", "simulatorModel": "iPhone 16",
        }
        cfg, _, _ = dashboard.build_job(spec, AVAILABLE, self.cfg, self.root)
        self.assertEqual(cfg["ios"]["candidate"]["runtimeVersion"], "26.5")
        same_device = {
            "mode": "compare-installed", "platform": "ios", "scenarios": ["flow.json"], "device": "test-sim",
            "baselineAppId": "example.baseline", "candidateAppId": "example.candidate",
        }
        _, args, identifiers = dashboard.build_job(same_device, AVAILABLE, self.cfg, self.root)
        self.assertEqual(identifiers, ["test-sim"])
        self.assertEqual(args[-2:], ["--candidate-app-id", "example.candidate"])

    def test_market_workflow_requires_two_physical_devices_and_a_scenario(self):
        spec = {
            "mode": "market-run", "platform": "android", "scenarios": ["flow.json"],
            "baselineDevice": "test-a", "candidateDevice": "test-b", "appId": "example.market",
        }
        _, args, _ = dashboard.build_job(spec, AVAILABLE, self.cfg, self.root)
        self.assertIn("--scenario", args)
        self.assertNotIn("--unsafe-full-crawl", args)
        self.assertNotIn("--app", args)
        with self.assertRaisesRegex(ValueError, "distinct physical"):
            dashboard.build_job({**spec, "candidateDevice": "test-a"}, AVAILABLE, self.cfg, self.root)
        with self.assertRaisesRegex(ValueError, "scenario"):
            dashboard.build_job({**spec, "scenarios": []}, AVAILABLE, self.cfg, self.root)

    def test_mapping_needs_only_the_baseline_for_each_workflow(self):
        examples = (
            ({"mode": "market-run", "platform": "android", "baselineDevice": "test-a", "appId": "example.market"},
             ["--device", "test-a", "--app-id", "example.market"]),
            ({"mode": "compare-installed", "platform": "ios", "device": "test-sim", "baselineAppId": "example.baseline"},
             ["--device", "test-sim", "--app-id", "example.baseline"]),
            ({"mode": "run", "platform": "ios", "baselineOS": "18.0", "appPath": "Sample.app", "simulatorModel": "iPhone 16"},
             ["--virtual-baseline"]),
        )
        for spec, expected in examples:
            with self.subTest(workflow=spec["mode"]):
                _, args, _, _ = dashboard.build_mapping_job(spec, AVAILABLE, self.cfg, self.root)
                self.assertEqual(args, ["map-screens", "--platform", spec["platform"], *expected])

    def test_only_the_current_mapping_prompt_accepts_a_response(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        stream = io.StringIO()
        workspace.job = {"status": "RUNNING", "mappingInput": {"id": "active"}}
        workspace._mapping_input = stream
        with self.assertRaisesRegex(ValueError, "no matching"):
            workspace.respond_to_mapping({"promptId": "stale", "decision": "continue"})
        self.assertEqual(stream.getvalue(), "")
        workspace.respond_to_mapping({"promptId": "active", "decision": "continue"})
        self.assertEqual(stream.getvalue(), "continue\n")
        self.assertNotIn("mappingInput", workspace.job)
        with self.assertRaisesRegex(ValueError, "no matching"):
            workspace.respond_to_mapping({"promptId": "active", "decision": "skip"})

    def test_mapping_stop_and_disconnected_prompt_clear_the_pending_request(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        for closed in (True, False):
            stream = io.StringIO()
            workspace.job = {"status": "RUNNING", "mappingInput": {"id": "active"}}
            workspace._mapping_input = stream
            response = {"promptId": "active", "decision": "stop"}
            if closed:
                stream.close()
                with self.assertRaisesRegex(ValueError, "session ended"):
                    workspace.respond_to_mapping(response)
            else:
                workspace.respond_to_mapping(response)
                self.assertEqual(stream.getvalue(), "stop\n")
                self.assertTrue(workspace.job["stopRequested"])
            self.assertNotIn("mappingInput", workspace.job)
            self.assertIsNone(workspace._mapping_input)

    def test_interrupted_keep_open_map_keeps_draft_and_reports_reason(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        map_id = "20261211-110000-000001-ad1fc000-screen-map"
        mapping = {"version": 1, "platform": "android", "appId": "example.baseline",
                   "screens": [{"id": "screen_0001", "path": [], "controls": []}],
                   "replayVerified": False, "stopReason": "The previous screen could not be verified."}
        dashboard.write_json(self.root / "runs" / map_id / "mapping" / "scenario.json",
                             screen_map.draft_scenario(map_id, mapping))
        workspace.job = {"mapId": map_id, "log": [], "checks": []}
        with patch.object(workspace, "_command", return_value=0):
            workspace._execute_mapping(self.cfg, ["map-screens", "--keep-open"], [],
                                       {"platform": "android", "appId": mapping["appId"]})
        self.assertEqual(workspace.snapshot()["status"], "BLOCKED")
        self.assertEqual(workspace.snapshot()["mappingError"], mapping["stopReason"])
        self.assertEqual(workspace.map_status()["id"], map_id)
        self.assertFalse(workspace.map_status()["canApprove"])

    def test_keep_open_mapping_passes_the_flag_for_an_installed_baseline(self):
        spec = {"mode": "compare-installed", "platform": "android", "device": "test-a",
                "baselineAppId": "example.baseline", "keepOpen": True}
        _, args, _, _ = dashboard.build_mapping_job(spec, AVAILABLE, self.cfg, self.root)
        self.assertIn("--keep-open", args)
        with self.assertRaisesRegex(ValueError, "installed baseline"):
            dashboard.build_mapping_job({**spec, "mode": "run"}, AVAILABLE, self.cfg, self.root)

    def test_only_reviewed_snapshot_reaches_comparison(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        spec = {
            "mode": "compare-installed", "platform": "android", "device": "test-a",
            "baselineAppId": "example.baseline", "candidateAppId": "example.candidate",
        }
        map_id = "20261211-110000-000001-ad1fc000-screen-map"
        folder = self.root / "runs" / map_id / "mapping"
        mapping = {"version": 1, "platform": "android", "appId": spec["baselineAppId"], "screens": [
            {"id": "screen_0001", "controls": [], "path": []},
        ]}
        draft = screen_map.draft_scenario(map_id, mapping)

        def command(args, _config, _secrets):
            if args[0] == "map-screens":
                self.assertNotIn("--candidate-app-id", args)
                dashboard.write_json(folder / "scenario.json", draft)
                with workspace.lock:
                    workspace.job["mapId"] = map_id
            elif args[0] == "check-readiness":
                with workspace.lock:
                    workspace.job["checks"].append({"status": "PASS"})
            elif args[0] == "compare-installed":
                path = Path(args[args.index("--scenario") + 1])
                approved = json.loads(path.read_text())
                self.assertEqual(path.name, "approved-scenario.json")
                screen_map.validate_review(approved)
                self.assertEqual(approved["steps"], draft["steps"])
                return 3
            return 0

        with patch.object(dashboard, "inventory", return_value=AVAILABLE), patch.object(
            workspace, "_command", side_effect=command,
        ) as execute:
            workspace.start_mapping(spec)
            workspace.worker.join(3)
            self.assertEqual(workspace.snapshot()["status"], "AWAITING_REVIEW")
            execute.assert_called_once()
            active = {**spec, "mapId": map_id, "mapDigest": workspace.map_status()["digest"]}
            with self.assertRaisesRegex(ValueError, "approval"):
                workspace.start({**spec, "scenarios": [str(folder / "scenario.json")]})
            with self.assertRaisesRegex(ValueError, "current screen map"):
                workspace.approve_mapping({**active, "mapDigest": "stale"})
            with self.assertRaisesRegex(ValueError, "baseline selection changed"):
                workspace.approve_mapping({**active, "baselineAppId": "example.other"})
            execute.assert_called_once()
            dashboard.write_json(folder / "scenario.json", {**draft, "steps": []})
            self.assertEqual(workspace.map_document(map_id)["steps"], draft["steps"])
            workspace.approve_mapping({**active, "candidateAppId": "", "approveOnly": True})
            execute.assert_called_once()
            screen_map.validate_review(json.loads((folder / "approved-scenario.json").read_text()))
            workspace.approve_mapping(active)
            workspace.worker.join(3)
        self.assertEqual([call.args[0][0] for call in execute.call_args_list],
                         ["map-screens", "check-readiness", "compare-installed"])
        self.assertTrue(workspace.map_status()["approved"])
        self.assertEqual(workspace.snapshot()["status"], "INVALID")

    def test_scripted_market_run_preserves_the_preinstalled_app(self):
        from osdiff import crawler, installed, market

        spec = importlib.util.spec_from_file_location("osdiff_dashboard_test_cli", ROOT / "osdiff.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        facts = {
            "platform": "android", "physicalDevice": True, "appId": "example.market",
            "appVersion": "1.0", "appBuild": "1", "marketOriginVerified": True,
            "model": "Test phone", "appActivity": ".ScenarioEntry",
        }
        targets = [
            {**facts, "deviceId": "test-a", "osVersion": "15"},
            {**facts, "deviceId": "test-b", "osVersion": "16"},
        ]

        launches = []

        class Driver:
            page_source = '<hierarchy><node class="Button"/></hierarchy>'

            def __init__(self):
                self.state = 1

            def query_app_state(self, _app):
                return self.state

            def execute_script(self, command, params):
                launches.append((command, params["component"]))
                self.state = 4
                return "Status: ok\n"

            def terminate_app(self, _app):
                self.state = 1
                return True

            def save_screenshot(self, path):
                Image.new("RGB", (8, 8)).save(path)
                return True

            def get_window_size(self):
                return {"width": 8, "height": 8}

            def quit(self):
                pass

        argv = ["osdiff", "--config", str(self.root / "config.json"), "market-run", "--platform", "android",
                "--app-id", "example.market", "--baseline-device", "test-a", "--candidate-device", "test-b",
                "--app-activity", ".ScenarioEntry", "--scenario", str(self.root / "flow.json")]
        self.cfg["comparison"]["checkpointSettleSeconds"] = 0
        (self.root / "config.json").write_text(json.dumps(self.cfg))
        with (
            patch.object(cli, "TOOL_ROOT", self.root),
            patch.object(sys, "argv", argv),
            patch.object(cli, "start_appium"),
            patch.object(cli, "stop_appium"),
            patch.object(market, "probe_android_market_device", side_effect=[
                *targets, targets[0], targets[1], *targets, targets[0], {**targets[1], "appBuild": "2"},
            ]) as probe,
            patch.object(installed.webdriver, "Remote", side_effect=[Driver(), Driver()]) as remote,
            patch.object(crawler, "crawl_baseline") as crawler_start,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(), 0)
            report = next(self.root.glob("runs/*/report"))
            validation = json.loads((report / "device-provenance.json").read_text())["validation"]
            self.assertTrue(all(facts["verified"] for facts in validation["postCaptureIdentity"].values()))
            remote.side_effect = [Driver(), Driver()]
            self.assertEqual(cli.main(), 3)
        self.assertEqual([call.kwargs["app_activity"] for call in probe.call_args_list], [".ScenarioEntry"] * 8)
        self.assertEqual([call.args[0] for call in probe.call_args_list], ["test-a", "test-b", "test-a", "test-b"] * 2)
        self.assertEqual(launches, [("mobile: startActivity", "example.market/.ScenarioEntry")] * 4)
        self.assertEqual(remote.call_count, 4)
        for call in remote.call_args_list:
            caps = call.kwargs["options"].to_capabilities()
            self.assertTrue(caps["appium:noReset"])
            self.assertNotIn("appium:app", caps)
        crawler_start.assert_not_called()
        self.assertTrue((report / "test-details.pdf").is_file())
        self.assertFalse((report / "coverage.json").exists())
        failed_report, = set(self.root.glob("runs/*/report")) - {report}
        validation = json.loads((failed_report / "device-provenance.json").read_text())["validation"]
        self.assertIn("candidate_post_capture_identity_unverified", validation["errors"])
        self.assertEqual(json.loads((failed_report / "summary.json").read_text())["overallStatus"], "INVALID")

    def test_checks_one_installed_app_without_scenarios(self):
        spec = {
            "mode": "compare-installed", "platform": "ios", "device": "test-sim",
            "baselineAppId": "example.baseline",
        }
        args, identifiers = dashboard.build_readiness_job(spec, AVAILABLE, self.cfg, self.root)
        self.assertEqual(args[-2:], ["--app-id", "example.baseline"])
        self.assertEqual(identifiers, ["test-sim"])
        self.assertNotIn("--scenario", args)

    def test_blocked_readiness_does_not_launch_comparison(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        spec = {
            "mode": "compare-installed", "platform": "ios", "scenarios": ["flow.json"], "device": "test-sim",
            "baselineAppId": "example.baseline", "candidateAppId": "example.candidate",
        }

        def blocked(args, _config, _secrets):
            self.assertEqual(args[0], "check-readiness")
            with workspace.lock:
                workspace.job["checks"].append({
                    "status": "BLOCKED", "check": "App launch", "message": "Signing failed",
                })
            return 1

        with patch.object(dashboard, "inventory", return_value=AVAILABLE), patch.object(
            workspace, "_command", side_effect=blocked,
        ) as command:
            workspace.start(spec)
            workspace.worker.join(3)
        command.assert_called_once()
        snapshot = workspace.snapshot()
        self.assertEqual(snapshot["status"], "BLOCKED")
        self.assertIsNone(snapshot["report"])
        self.assertEqual(snapshot["checks"][0]["check"], "App launch")

    def test_comparison_start_error_after_readiness_is_reported(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        spec = {
            "mode": "compare-installed", "platform": "ios", "scenarios": ["flow.json"], "device": "test-sim",
            "baselineAppId": "example.baseline", "candidateAppId": "example.candidate",
        }

        def command(args, _config, _secrets):
            if args[0] == "check-readiness":
                with workspace.lock:
                    workspace.job["checks"].append({"status": "PASS"})
                return 0
            raise OSError("comparison process did not start")

        with patch.object(dashboard, "inventory", return_value=AVAILABLE), patch.object(
            workspace, "_command", side_effect=command,
        ):
            workspace.start(spec)
            workspace.worker.join(3)
        snapshot = workspace.snapshot()
        self.assertEqual((snapshot["phase"], snapshot["status"], snapshot["exitCode"]), ("comparison", "ERROR", 1))
        self.assertIsNone(snapshot["report"])
        self.assertIn("comparison process did not start", snapshot["log"])

    def test_apps_are_listed_only_for_discovered_devices(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        device = {"id": "test-a", "virtual": False}
        app = {"id": "example.market", "name": "Example"}
        with patch.object(dashboard, "_android_devices", return_value=[device]), patch.object(
            dashboard.app_catalog, "installed_apps", return_value=[app],
        ) as catalog:
            self.assertEqual(workspace.list_apps({"platform": "android", "device": "test-a"}), [app])
            with self.assertRaisesRegex(ValueError, "unavailable"):
                workspace.list_apps({"platform": "android", "device": "other"})
        catalog.assert_called_once_with("android", device)

    def test_http_rejects_cross_origin_posts_and_serves_scoped_reports(self):
        workspace = dashboard.Dashboard(self.root, "config.json")
        run_id = "20261203-101106-606207-1e5989a0-installed"
        report = self.root / "runs" / run_id / "report"
        report.mkdir(parents=True)
        (report / "index.html").write_text("<p>Local result</p>")
        (report / "summary.json").write_text('{"overallStatus":"PASS","checkpoints":1}')
        (report / "input-files").mkdir()
        (report / "input-files/input-001.xlsx").write_bytes(b"Workbook snapshot")
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        server.dashboard = workspace
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"

        with urlopen(base + f"/reports/{run_id}/index.html") as response:
            self.assertIn(b"Local result", response.read())
        with urlopen(base + f"/reports/{run_id}/input-files/input-001.xlsx") as response:
            self.assertEqual(response.read(), b"Workbook snapshot")
        with self.assertRaises(HTTPError) as error:
            urlopen(base + f"/reports/{run_id}/%2e%2e/%2e%2e/%2e%2e/config.json")
        self.assertEqual(error.exception.code, 404)

        def submit(origin):
            return urlopen(Request(base + "/api/start", data=b"{}", headers={
                "Origin": origin, "Content-Type": "application/json", "X-OSDiff-Token": workspace.token,
            }))

        with patch.object(workspace, "start") as start:
            with self.assertRaises(HTTPError) as error:
                submit("http://outside.example")
            self.assertEqual(error.exception.code, 403)
            start.assert_not_called()
            with submit(base) as response:
                self.assertEqual(response.status, 202)
            start.assert_called_once_with({})
