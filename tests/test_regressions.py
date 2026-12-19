"""Artifact comparison, HTML escaping, and scenario-ordering regressions.

Fixtures use temporary PNG/XML/JSON files and mocked device sessions.
"""

import importlib.util
import json
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]

from osdiff.compare import compare_platform, hierarchy_ratio, write_report

try:
    from osdiff import runner
    APPIUM_CLIENT_AVAILABLE = True
except ModuleNotFoundError:
    runner = None
    APPIUM_CLIENT_AVAILABLE = False


class ComparatorRegressionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "pixelThreshold": 18,
            "visualBlurRadius": 0,
            "changedPixelRatioWarning": 0.01,
            "changedPixelRatioFailure": 0.05,
            "meanDifferenceWarning": 0.015,
            "durationRegressionFactor": 1.75,
            "minimumDurationRegressionSeconds": 1.0,
            "hierarchyChangeWarningRatio": 0.15,
            "hierarchyAttributes": ["class", "resource-id", "enabled"],
            "ignoreRegions": {"android": [], "ios": []},
        }

    def _write_summary(self, root, target, entries):
        path = root / "android" / target
        path.mkdir(parents=True, exist_ok=True)
        (path / "run-summary.json").write_text(json.dumps(entries), encoding="utf-8")

    def _checkpoint(self, root, target, scenario="flow", cp="home", color=(255, 255, 255)):
        folder = root / "android" / target / scenario / cp
        folder.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (100, 200), color).save(folder / "screen.png")
        (folder / "source.xml").write_text(
            '<hierarchy><node class="Button" resource-id="home" enabled="true"/></hierarchy>',
            encoding="utf-8",
        )
        state = {
            "scenario": scenario, "checkpoint": cp, "platform": "android",
            "assertions": [{"type": "element_present", "passed": True, "message": "ok"}],
            "recentActions": [{"type": "tap", "status": "passed", "durationSeconds": 0.2}],
        }
        (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def test_zero_checkpoints_is_invalid_not_pass(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_summary(root, "baseline", [{"scenario": "flow", "status": "passed"}])
            self._write_summary(root, "candidate", [{"scenario": "flow", "status": "passed"}])
            results = compare_platform(root, "android", self.cfg, root / "report")
            summary = write_report(root / "report", results, "Test")
            self.assertGreater(summary["invalid"], 0)
            self.assertTrue(Path(summary["pdfReport"]).read_bytes().startswith(b"%PDF-"))
            self.assertTrue(any("no_checkpoints_captured" in r["reasons"] for r in results))

    def test_pass_needs_readable_summaries_and_checkpoint_state(self):
        for filename, contents in (("run-summary.json", "invalid json"), ("run-summary.json", "[]"),
                                   ("state.json", "{}"), ("state.json", "invalid json")):
            with self.subTest(filename=filename, contents=contents), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                for role in ("baseline", "candidate"):
                    self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                    self._checkpoint(root, role)
                    target = root / "android" / role
                    if filename == "state.json":
                        target /= "flow/home"
                    (target / filename).write_text(contents)
                report = root / "report"
                rows = compare_platform(root, "android", self.cfg, report)
                self.assertEqual(write_report(report, rows)["overallStatus"], "INVALID")
                self.assertEqual(set(next(row for row in rows if row["checkpoint"] == "home")["images"]) & {
                    "baseline", "candidate"}, {"baseline", "candidate"})

    def test_expected_checkpoint_cannot_disappear_from_both_targets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed",
                                                 "checkpointsCaptured": ["home", "details"]}])
                self._checkpoint(root, role)
            rows = compare_platform(root, "android", self.cfg, root / "report")
            lost = next(row for row in rows if row["checkpoint"] == "details")
            self.assertEqual(lost["comparisonStatus"], "INVALID")
            self.assertEqual(write_report(root / "report", rows)["overallStatus"], "INVALID")

    def test_candidate_session_setup_failure_is_invalid(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self._write_summary(root, "baseline", [{"scenario": "flow", "status": "passed"}])
            self._checkpoint(root, "baseline")
            scenario = {"name": "flow", "steps": [{"type": "checkpoint", "id": "home"}]}
            with patch.object(runner.webdriver, "Remote", side_effect=RuntimeError("connection failed")):
                result = runner.run_scenario("", {"udid": "synthetic"}, "android", scenario, root)
            self.assertTrue(result["setupFailed"])
            self._write_summary(root, "candidate", [result])
            rows = compare_platform(root, "android", self.cfg, root / "report")
            self.assertTrue(any("candidate_session_setup_failed" in row["reasons"] for row in rows))
            self.assertEqual(write_report(root / "report", rows)["overallStatus"], "INVALID")

    def test_single_label_change_is_reviewed_in_large_hierarchy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for role, label in (("baseline", "Original"), ("candidate", "Updated")):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                self._checkpoint(root, role)
                nodes = f'<node class="label" resource-id="label" text="{label}"/>' + '<node class="other"/>' * 49
                (root / "android" / role / "flow/home/source.xml").write_text(f"<hierarchy>{nodes}</hierarchy>")
            row, = compare_platform(root, "android", self.cfg, root / "report")
            self.assertEqual(row["comparisonStatus"], "REVIEW")
            self.assertIn("ui_semantics_changed", row["reasons"])

    def test_default_wrapper_state_does_not_create_a_semantic_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                self._checkpoint(root, role)
                nodes = '<node class="Text" text="Sample" enabled="true"/>' * 50
                if role == "candidate":
                    nodes += '<node class="Wrapper" enabled="true" checked="false"/>'
                (root / "android" / role / "flow/home/source.xml").write_text(f"<hierarchy>{nodes}</hierarchy>")
            row, = compare_platform(root, "android", self.cfg, root / "report")
            self.assertEqual(row["comparisonStatus"], "PASS")

    def test_crawler_navigation_and_infrastructure_failures_have_distinct_rows(self):
        for kind, status in (("navigation", "FAIL"), ("evidence", "INVALID")):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                self._checkpoint(root, "baseline")
                self._write_summary(root, "baseline", [{"scenario": "flow", "status": "passed",
                                                       "checkpointsCaptured": ["home"]}])
                self._write_summary(root, "candidate", [{"scenario": "flow", "status": "passed",
                                                        "checkpointsExpected": ["home"], "checkpointsCaptured": [],
                                                        "checkpointFailures": {"home": {
                                                            "kind": kind, "error": "fixture failure", "trace": [],
                                                        }}}])
                rows = compare_platform(root, "android", self.cfg, root / "report")
                row, = rows
                self.assertEqual(row["comparisonStatus"], status)
                self.assertEqual(row["behaviorRegressions"][0]["error"], "fixture failure")
                summary = write_report(root / "report", rows, coverage={"android": {"coverageStatus": "PARTIAL"}})
                self.assertEqual(summary["overallStatus"], "INVALID")

    def test_overlay_highlights_counted_blue_channel_changes(self):
        from osdiff.compare import visual

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            Image.new("RGB", (10, 10), (0, 0, 0)).save(root / "baseline.png")
            Image.new("RGB", (10, 10), (0, 0, 60)).save(root / "candidate.png")
            diff = root / "diff.png"
            metrics = visual(root / "baseline.png", root / "candidate.png", diff, self.cfg, "android")
            self.assertEqual(metrics["changedPixelRatio"], 1)
            with Image.open(diff) as image:
                self.assertGreater(image.getpixel((5, 5))[0], 0)

    def test_combined_image_marks_changed_regions_without_changing_the_score(self):
        from osdiff.compare import _change_regions, visual

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = Image.new("RGB", (120, 240), "white")
            candidate = base.copy()
            draw = ImageDraw.Draw(candidate)
            draw.rectangle((24, 32, 47, 55), fill="black")
            draw.rectangle((66, 140, 95, 159), fill="black")
            base.save(root / "baseline.png")
            candidate.save(root / "candidate.png")
            cfg = {"visualBlurRadius": 0, "ignoreRegions": {"android": [
                {"x": 66, "y": 140, "width": 30, "height": 20},
            ]}}
            comparison = root / "comparison.png"
            with patch("osdiff.difference_types.shutil.which", return_value=None):
                metrics = visual(root / "baseline.png", root / "candidate.png", root / "diff.png", cfg, "android",
                                 comparison_out=comparison, design_reference=True)
            self.assertEqual(metrics["changedPixelRatio"], 24 * 24 / (120 * 240 - 30 * 20))
            self.assertEqual(metrics["differenceRegions"], [{"number": 1, "bounds": [24, 32, 48, 56], "kind": "Color"}])
            with Image.open(comparison) as image:
                self.assertEqual(image.crop((72, 114, 192, 354)).tobytes(), base.tobytes())
                self.assertEqual(image.crop((314, 114, 434, 354)).tobytes(), candidate.tobytes())
                difference = image.crop((556, 114, 676, 354))
                self.assertIn((155, 0, 64), {color for _, color in difference.getcolors(1024)})
                ignored = difference.crop((66, 140, 96, 160))
                self.assertEqual(ignored.getextrema(), ((83, 83), (98, 98), (120, 120)))

            mask = Image.new("L", (120, 240))
            ImageDraw.Draw(mask).rectangle((24, 32, 47, 55), fill=255)
            mask.putpixel((100, 180), 255)
            self.assertEqual(_change_regions(mask), [(24, 32, 48, 56), (100, 180, 101, 181)])

    def test_figma_region_types_use_ocr_and_image_geometry(self):
        from osdiff.difference_types import classify

        baseline = Image.new("RGB", (240, 360), "white")
        candidate = baseline.copy()
        before, after = ImageDraw.Draw(baseline), ImageDraw.Draw(candidate)
        before.rectangle((25, 25, 95, 65), fill="red")
        after.rectangle((25, 25, 95, 65), fill="blue")
        before.ellipse((60, 105, 104, 145), fill="black")
        after.ellipse((69, 111, 113, 151), fill="black")
        before.rectangle((60, 245, 110, 298), fill="black")
        after.polygon([(60, 298), (110, 298), (88, 245)], fill="black")
        text = (30, 180, 130, 216)
        regions = [(25, 25, 96, 66), (60, 105, 114, 152), text, (60, 245, 111, 299)]
        with (patch("osdiff.difference_types.shutil.which", return_value="tesseract"),
              patch("osdiff.difference_types._read_text", side_effect=[[('Save file', text)], [('Delete file', text)]])):
            annotations = classify(baseline, candidate, regions)
        self.assertEqual([item["kind"] for item in annotations], ["Color", "Position", "Text / string", "Image / content"])
        with (patch("osdiff.difference_types.shutil.which", return_value="tesseract"),
              patch("osdiff.difference_types._read_text",
                    side_effect=[[('Save file', text)], [('Save file', (38, 180, 138, 216))]])):
            annotation, = classify(baseline, candidate, [text])
        self.assertEqual(annotation["kind"], "Position / size")

    def test_invalid_rows_do_not_inflate_valid_checkpoint_count(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                for checkpoint in ("home", "details"):
                    self._checkpoint(root, role, cp=checkpoint)
            (root / "android/candidate/flow/details/source.xml").write_text("<hierarchy/>")
            rows = compare_platform(root, "android", self.cfg, root / "report")
            summary = write_report(root / "report", rows)
            self.assertEqual((summary["totalCheckpoints"], summary["checkpoints"]), (2, 1))
            self.assertTrue((root / "report" / "screen-captures").is_dir())
            self.assertTrue((root / "report" / "screen-comparisons").is_dir())

    def test_exports_captures_and_comparison_with_measured_pixel_map(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = root / "report"
            cfg = dict(self.cfg, ignoreRegions={"android": [{"x": 0, "y": 0, "width": 100, "height": 25}]})
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                self._checkpoint(root, role, cp="details #1", color=(0, 0, 0))
            source = root / "android" / "candidate" / "flow" / "details #1" / "screen.png"
            with Image.new("RGB", (100, 200), "black") as changed:
                draw = ImageDraw.Draw(changed)
                draw.rectangle((0, 0, 99, 24), fill="white")
                draw.rectangle((20, 60, 59, 99), fill=(30, 0, 0))
                changed.save(source)

            results = compare_platform(root, "android", cfg, report)
            result, = results
            self.assertEqual(result["comparisonStatus"], "FAIL")
            self.assertAlmostEqual(result["visual"]["changedPixelRatio"], 1600 / 17500)
            images = result["images"]
            self.assertTrue(images["candidate"].startswith("screen-captures/"))
            self.assertEqual((report / images["candidate"]).read_bytes(), source.read_bytes())
            self.assertTrue(images["comparison"].startswith("screen-comparisons/"))
            with Image.open(report / images["comparison"]) as combined:
                # The third panel retains the 100x200 fixture at native scale.
                map_panel = combined.crop((566, 114, 666, 314))
                self.assertEqual(map_panel.getpixel((40, 10)), (83, 98, 120))
                red, _, blue = map_panel.getpixel((40, 80))
                self.assertGreater(red, 100)
                self.assertGreater(blue, 50)
                self.assertEqual(map_panel.getpixel((40, 120)), (0, 0, 0))
            write_report(report, results)
            self.assertIn(
                "screen-comparisons/android/flow/details%20%231/comparison.png",
                (report / "index.html").read_text(),
            )

    def test_saves_available_capture_when_paired_screenshot_is_missing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = root / "report"
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                self._checkpoint(root, role)
            (root / "android" / "candidate" / "flow" / "home" / "screen.png").unlink()

            results = compare_platform(root, "android", self.cfg, report)
            row, = results
            self.assertEqual(row["comparisonStatus"], "INVALID")
            self.assertIn("candidate_screenshot_missing", row["reasons"])
            self.assertEqual(set(row["images"]), {"baseline"})
            self.assertTrue((report / row["images"]["baseline"]).is_file())
            self.assertEqual(write_report(report, results)["overallStatus"], "INVALID")

    def test_existing_corrupt_screenshot_does_not_break_report_export(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = root / "report"
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                self._checkpoint(root, role)
            (root / "android" / "candidate" / "flow" / "home" / "screen.png").write_bytes(b"not a PNG")
            results = compare_platform(root, "android", self.cfg, report)
            row, = results
            self.assertIn("candidate_screenshot_unavailable", row["reasons"])
            self.assertEqual(set(row["images"]), {"baseline"})
            self.assertEqual(write_report(report, results)["overallStatus"], "INVALID")
            self.assertIn(b"/Subtype /Image", (report / "test-details.pdf").read_bytes())

    def test_empty_hierarchy_cannot_pass_with_identical_screenshots(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for role in ("baseline", "candidate"):
                self._write_summary(root, role, [{"scenario": "flow", "status": "passed"}])
                self._checkpoint(root, role)
                (root / "android" / role / "flow" / "home" / "source.xml").write_text("<hierarchy/>")
            row, = compare_platform(root, "android", self.cfg, root / "report")
            self.assertEqual(row["comparisonStatus"], "INVALID")
            self.assertIn("hierarchy_capture_invalid", row["reasons"])
            self.assertEqual(row["visual"]["changedPixelRatio"], 0)

    def test_baseline_failure_marks_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_summary(root, "baseline", [{"scenario": "flow", "status": "failed", "error": "login broken"}])
            self._write_summary(root, "candidate", [{"scenario": "flow", "status": "passed"}])
            self._checkpoint(root, "baseline")
            self._checkpoint(root, "candidate")
            results = compare_platform(root, "android", self.cfg, root / "report")
            self.assertTrue(any(r.get("comparisonStatus") == "INVALID" for r in results))

    def test_candidate_failure_after_checkpoint_is_critical(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._write_summary(root, "baseline", [{"scenario": "flow", "status": "passed"}])
            self._write_summary(root, "candidate", [{"scenario": "flow", "status": "failed", "error": "logout tap failed"}])
            self._checkpoint(root, "baseline")
            self._checkpoint(root, "candidate")
            results = compare_platform(root, "android", self.cfg, root / "report")
            execution = [r for r in results if "candidate_execution_failed" in r.get("reasons", [])]
            self.assertEqual(len(execution), 1)
            self.assertEqual(execution[0]["riskScore"], 98)
            summary = write_report(root / "report", results, "Test")
            self.assertEqual(summary["invalid"], 0)
            self.assertGreater(summary["highRisk"], 0)

    def test_duplicate_hierarchy_nodes_are_not_lost(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = root / "a.xml"
            b = root / "b.xml"
            a.write_text('<hierarchy><node class="Button" resource-id="x"/><node class="Button" resource-id="x"/></hierarchy>')
            b.write_text('<hierarchy><node class="Button" resource-id="x"/></hierarchy>')
            self.assertGreater(hierarchy_ratio(a, b, self.cfg), 0.0)

    def test_report_html_escapes_dynamic_values(self):
        with tempfile.TemporaryDirectory() as td:
            report = Path(td)
            results = [{
                "platform": "android",
                "scenario": "<script>alert(1)</script>",
                "checkpoint": "home",
                "comparisonStatus": "PASS",
                "riskScore": 0,
                "severity": "Low",
                "reasons": [],
                "behaviorRegressions": [],
                "hierarchyChangeRatio": 0.0,
                "visual": {},
                "missingBaseline": False,
                "missingCandidate": False,
            }]
            write_report(report, results, "<b>unsafe</b>")
            text = (report / "index.html").read_text(encoding="utf-8")
            self.assertNotIn("<script>alert(1)</script>", text)
            self.assertIn("&lt;script&gt;", text)
            self.assertNotIn("<b>unsafe</b> —", text)


@unittest.skipUnless(APPIUM_CLIENT_AVAILABLE, "Appium Python client not installed; run setup-local first")
class VirtualOSGateTests(unittest.TestCase):
    def test_all_platforms_keeps_a_skipped_target_in_the_report(self):
        spec = importlib.util.spec_from_file_location("osdiff_scope_fixture", ROOT / "osdiff.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scenario = root / "flow.json"
            scenario.write_text('{"name":"flow","steps":[{"type":"checkpoint","id":"home"}]}')
            argv = ["osdiff", "--config", str(ROOT / "config/local-config.json"), "run",
                    "--platform", "all", "--scenario", str(scenario)]
            with (
                patch.object(cli, "TOOL_ROOT", root),
                patch.object(sys, "argv", argv),
                patch.object(cli.platform, "system", return_value="Linux"),
                patch.object(cli, "start_appium"),
                patch.object(cli, "stop_appium"),
                patch.object(cli, "run_one_platform") as platform_run,
                patch.object(cli, "compare_platform", return_value=[]),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(cli.main(), 3)
            self.assertEqual([call.args[1] for call in platform_run.call_args_list], ["android"])
            summary = json.loads(next(root.glob("runs/*/report/summary.json")).read_text())
            self.assertEqual(summary["overallStatus"], "INVALID")
            self.assertIn("ios", summary["runDetails"]["skippedPlatforms"])

    def test_virtual_scenario_identifiers_are_validated_before_appium(self):
        spec = importlib.util.spec_from_file_location("osdiff_paths_fixture", ROOT / "osdiff.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        flow = {"name": "flow", "steps": [{"type": "checkpoint", "id": "home"}]}
        cases = [
            [flow, {**flow, "name": "Flow"}],
            [{**flow, "steps": [*flow["steps"], {"type": "checkpoint", "id": "HOME"}]}],
            [{**flow, "steps": [{"type": "checkpoint", "id": "nested/home"}]}],
        ]
        for documents in cases:
            with self.subTest(documents=documents), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                argv = ["osdiff", "--config", str(ROOT / "config/local-config.json"), "run", "--platform", "android"]
                for index, document in enumerate(documents):
                    path = root / f"{index}.json"
                    path.write_text(json.dumps(document))
                    argv.extend(["--scenario", str(path)])
                with (
                    patch.object(cli, "TOOL_ROOT", root),
                    patch.object(sys, "argv", argv),
                    patch.object(cli, "start_appium") as start,
                    redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(cli.main(), 1)
                start.assert_not_called()

    def test_virtual_commands_reject_identical_or_unverified_booted_os(self):
        from osdiff import crawler

        spec = importlib.util.spec_from_file_location("virtual_os_cli", ROOT / "osdiff.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        for mode in ("run", "auto-run"):
            for candidate_os in ("35", None):
                with self.subTest(mode=mode, candidate_os=candidate_os), tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    app = root / "fixture.apk"
                    app.touch()
                    scenario = root / "flow.json"
                    scenario.write_text('{"name":"flow","steps":[{"type":"checkpoint","id":"home"}]}')
                    cfg = json.loads((ROOT / "config" / "local-config.json").read_text())
                    cfg["android"]["appPath"] = str(app)
                    cfg["android"]["baseline"]["apiLevel"] = "35"
                    cfg["android"]["candidate"]["apiLevel"] = "36"
                    config = root / "config.json"
                    config.write_text(json.dumps(cfg))
                    argv = ["osdiff", "--config", str(config), mode, "--platform", "android"]
                    if mode == "run":
                        argv.extend(["--scenario", str(scenario)])
                    devices = [
                        {"udid": "fixture-old", "actualApiLevel": "35"},
                        {"udid": "fixture-new", "actualApiLevel": candidate_os},
                    ]
                    with (
                        patch.object(cli, "TOOL_ROOT", root),
                        patch.object(sys, "argv", argv),
                        patch.object(cli, "start_appium"),
                        patch.object(cli, "stop_appium"),
                        patch.object(cli.devices, "prepare_android", side_effect=devices),
                        patch.object(cli.devices, "stop_android") as stop,
                        patch.object(cli.report_metadata, "binary_details", return_value={
                            "appId": cfg["android"]["appPackage"], "appVersion": "1.0", "appBuild": "1"}),
                        patch.object(cli.report_metadata, "virtual_device_details", return_value={}),
                        patch.object(runner, "run_target", return_value=[]) as scripted,
                        patch.object(crawler, "crawl_baseline", return_value={}),
                        patch.object(crawler, "replay_candidate_graph") as replay,
                        redirect_stdout(io.StringIO()),
                        redirect_stderr(io.StringIO()) as stderr,
                    ):
                        self.assertEqual(cli.main(), 1)
                    self.assertIn("Distinct booted android OS versions or builds are required", stderr.getvalue())
                    self.assertEqual(stop.call_count, 2)
                    self.assertEqual(scripted.call_count, int(mode == "run"))
                    replay.assert_not_called()
                    summary = json.loads(next(root.glob("runs/*/report/summary.json")).read_text())
                    self.assertEqual(summary["overallStatus"], "INVALID")
        with self.assertRaises(RuntimeError):
            cli._verify_virtual_os_difference("ios", {"runtimeVersion": "26.0"}, {"runtimeVersion": "26.0.0"})
        cli._verify_virtual_os_difference("ios", {"runtimeVersion": "26.0"}, {"runtimeVersion": "26.1"})
        cli._verify_virtual_os_difference(
            "android",
            {"actualApiLevel": "35", "securityPatch": "2026-11-01"},
            {"actualApiLevel": "35", "securityPatch": "2026-12-01"},
        )


@unittest.skipUnless(APPIUM_CLIENT_AVAILABLE, "Appium Python client not installed; run setup-local first")
class RunnerOrderingTests(unittest.TestCase):
    def test_continue_on_failure_collects_remaining_actions_and_fails_non_strict_run(self):
        scenario = {"name": "flow", "steps": [
            {"type": "checkpoint", "id": "home"},
            {"type": "tap", "continueOnFailure": True},
            {"type": "sleep", "seconds": 0},
        ]}
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(runner, "_checkpoint", return_value=[]),
            patch.object(runner, "_execute", side_effect=[RuntimeError("fixture failure"), None]),
        ):
            result = runner.run_scenario("", {}, "android", scenario, Path(folder), session=object())
            self.assertEqual(result["status"], "failed")
            self.assertEqual([action["status"] for action in result["actions"]], ["failed", "passed"])
            self.assertEqual(result["checkpointsCaptured"], ["home"])

    def test_strict_virtual_run_fails_a_baseline_assertion(self):
        class Driver:
            page_source = "<hierarchy/>"

            def save_screenshot(self, path):
                Image.new("RGB", (8, 8)).save(path)
                return True

            def get_window_size(self):
                return {"width": 8, "height": 8}

            def quit(self):
                pass

        scenario = {
            "name": "flow",
            "steps": [{"type": "checkpoint", "id": "home", "settleSeconds": 0,
                       "assertions": [{"type": "element_present"}]}],
        }
        assertion = {"type": "element_present", "passed": False, "message": "Missing label"}
        with tempfile.TemporaryDirectory() as td, patch.object(runner, "_assertion", return_value=assertion):
            result = runner.run_scenario(
                "http://127.0.0.1:4723", {"udid": "test", "strictScenarioEvidence": True},
                "android", scenario, Path(td), session=Driver(),
            )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["checkpointsCaptured"], ["home"])
            self.assertIn("Checkpoint assertions failed", result["error"])

    def test_checkpoint_assertions_run_before_capture(self):
        events = []

        class FakeDriver:
            page_source = "<hierarchy/>"
            def save_screenshot(self, path):
                events.append("screenshot")
                Image.new("RGB", (10, 10), "white").save(path)
            def get_window_size(self):
                return {"width": 10, "height": 10}

        def fake_assertion(driver, platform, assertion):
            events.append("assertion")
            return {"type": "element_present", "passed": True, "message": "ok"}

        with tempfile.TemporaryDirectory() as td, patch.object(runner, "_assertion", side_effect=fake_assertion):
            step = {"type": "checkpoint", "id": "home", "assertions": [{"type": "element_present"}], "settleSeconds": 0}
            runner._checkpoint(FakeDriver(), "android", "flow", step, [], Path(td), 0)
            self.assertEqual(events[:2], ["assertion", "screenshot"])


class PathResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("osdiff_cli", ROOT / "osdiff.py")
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def test_tool_root_is_script_directory(self):
        self.assertEqual(self.cli.TOOL_ROOT, ROOT)

    def test_relative_paths_resolve_from_config_directory(self):
        with tempfile.TemporaryDirectory() as td:
            config_dir = Path(td) / "config"
            config_dir.mkdir()
            cfg = {"_configDir": str(config_dir)}
            resolved = self.cli.resolve_path(cfg, "../apps/app.apk")
            self.assertEqual(Path(resolved), (Path(td) / "apps" / "app.apk").resolve())


if __name__ == "__main__":
    unittest.main()
