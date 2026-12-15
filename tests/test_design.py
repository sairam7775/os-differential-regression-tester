"""Check approved design comparison results with synthetic UI screenshots."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from osdiff import compare, design, market, screen_map


class DesignComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.report = compare.prepare_report_dir(self.root / "report")
        self.output = self.root / "android"
        self.manifest = self.root / "manifest.json"
        self.frames = [{"scenario": "mock", "checkpoint": "settings", "frame": "Mock Settings", "png": "settings.png",
                        "screenshotSize": [120, 220], "crop": [10, 10, 110, 210]}]
        self.scenarios = [{"name": "mock", "steps": [{"id": "settings", "type": "checkpoint"}]}]
        self.reference = Image.new("RGB", (100, 200), "#f9faff")
        ImageDraw.Draw(self.reference).rectangle((12, 28, 72, 50), fill="#12714f")
        self.reference.save(self.root / "settings.png")
        self.capture = self.output / "mock" / "settings" / "screen.png"
        self.capture.parent.mkdir(parents=True)

    def evaluate(self, candidate, *, status="passed"):
        self.manifest.write_text(json.dumps({"version": 1, "revision": "Mock v1", "frames": self.frames}))
        (self.output / "run-summary.json").write_text(json.dumps([
            {"scenario": "mock", "status": status, "checkpointsCaptured": ["settings"]},
        ]))
        candidate.save(self.capture)
        revision, frames = design.load_manifest(self.manifest, self.scenarios, "android")
        references = design.stage_references(frames, self.report)
        results = design.evaluate(self.output, self.report, "android", references, {})
        summary = compare.write_report(self.report, results, run_details={
            "mode": "compare-design", "platform": "android", "designReference": {"revision": revision},
        })
        return results[0], summary

    def candidate(self, viewport):
        image = Image.new("RGB", (120, 220), "#202020")
        image.paste(viewport, (10, 10))
        return image

    def test_mock_fits_after_explicit_crop_and_writes_comparison_pdf(self):
        row, summary = self.evaluate(self.candidate(self.reference))
        self.assertEqual(row["visual"]["changedPixelRatio"], 0)
        self.assertEqual(summary["overallStatus"], "PASS")
        self.assertIn("Mock v1", (self.report / "index.html").read_text())
        self.assertTrue((self.report / row["images"]["comparison"]).is_file())
        self.assertTrue((self.report / "test-details.pdf").read_bytes().startswith(b"%PDF"))

    def test_mock_missing_button_exceeds_tolerance(self):
        changed = Image.new("RGB", self.reference.size, "#f9faff")
        row, summary = self.evaluate(self.candidate(changed))
        self.assertEqual(summary["overallStatus"], "FAIL")
        self.assertGreater(row["visual"]["changedPixelRatio"], .005)

    def test_viewport_mismatch_is_invalid_even_when_cropped_area_would_fit(self):
        row, summary = self.evaluate(Image.new("RGB", (130, 220), "#f9faff"))
        self.assertEqual(summary["overallStatus"], "INVALID")
        self.assertIn("Expected screenshot size", row["reasons"][1])
        self.assertNotIn("visual", row)

    def test_failed_scenario_cannot_pass_with_matching_png(self):
        row, summary = self.evaluate(self.candidate(self.reference), status="failed")
        self.assertEqual(summary["overallStatus"], "INVALID")
        self.assertNotIn("comparison", row["images"])

    def test_narrow_dynamic_mask_keeps_visual_check_valid(self):
        self.frames[0]["ignoreRegions"] = [[0, 0, 20, 12]]
        changed = self.reference.copy()
        ImageDraw.Draw(changed).rectangle((0, 0, 19, 11), fill="#222222")
        row, summary = self.evaluate(self.candidate(changed))
        self.assertEqual(summary["overallStatus"], "PASS")
        self.assertEqual(row["visual"]["changedPixelRatio"], 0)

    def test_viewport_grouping_uses_capture_from_the_matching_display_size(self):
        frame_a = self.frames[0]
        frame_b = {"scenario": "mock", "checkpoint": "expanded", "frame": "Expanded Settings", "png": "expanded.png"}
        expanded = Image.new("RGB", (90, 210), "navy")
        expanded.save(self.root / "expanded.png")
        self.scenarios[0]["steps"].append({"id": "expanded", "type": "checkpoint"})
        self.manifest.write_text(json.dumps({"version": 1, "revision": "Mock v1", "frames": [frame_a, frame_b]}))
        _, frames = design.load_manifest(self.manifest, self.scenarios, "android")
        references = design.stage_references(frames, self.report)
        for size, name, capture in [("120x220", "settings", self.candidate(self.reference)),
                                    ("90x210", "expanded", expanded)]:
            base = self.output / size
            target = base / "mock" / name
            target.mkdir(parents=True)
            capture.save(target / "screen.png")
            (base / "run-summary.json").write_text(json.dumps([
                {"scenario": "mock", "status": "passed", "checkpointsCaptured": [name]},
            ]))
        results = design.evaluate(self.output, self.report, "android", references, {}, by_viewport=True)
        self.assertEqual([row["comparisonStatus"] for row in results], ["PASS", "PASS"])

    def test_android_viewport_restores_existing_overrides_after_capture_error(self):
        physical = {"size": "1080x2364", "density": "390"}
        original = {"size": "900x1600", "density": None}
        overrides = original.copy()

        def adb(serial, shell, wm, field, *values):
            self.assertEqual((serial, shell, wm), ("test-device", "shell", "wm"))
            if values:
                overrides[field] = None if values[0] == "reset" else values[0]
            lines = [f"Physical {field}: {physical[field]}"]
            if overrides[field]:
                lines.append(f"Override {field}: {overrides[field]}")
            return "\n".join(lines)

        evidence = {}
        with patch.object(market, "_adb", side_effect=adb):
            with self.assertRaisesRegex(ValueError, "capture failed"):
                with design.android_viewport("test-device", (720, 1280), 320, evidence):
                    self.assertEqual(overrides, {"size": "720x1280", "density": "320"})
                    raise ValueError("capture failed")
        self.assertEqual(overrides, original)
        self.assertTrue(evidence["restored"])

    def test_current_and_ios_routes_reject_android_display_overrides(self):
        url = "http://127.0.0.1:4723"
        with self.assertRaisesRegex(ValueError, "local Android"):
            design.viewport_density("match", None, "android", url, current=True)
        with self.assertRaisesRegex(ValueError, "local Android"):
            design.viewport_density("match", None, "ios", url)
        self.assertEqual(design.viewport_density("match", "320", "android", url), 320)

    def test_screen_name_uses_app_matched_approved_route(self):
        example = {
            "name": "mapped_example", "steps": [
                {"type": "mapped_relaunch"}, {"type": "checkpoint", "mappedScreen": "screen_home", "id": "screen_home"},
                {"type": "mapped_relaunch"}, {"type": "checkpoint", "mappedScreen": "screen_settings", "id": "screen_settings"},
            ],
            "screenMap": {"version": 1, "appId": "example.app", "platform": "android", "screens": [
                {"title": "Home", "id": "screen_home", "path": []},
                {"title": "Settings", "id": "screen_settings", "path": [{"label": "Settings"}]},
            ]},
        }
        map_id = "20261215-091401-411758-4c0f2ae3-screen-map"
        path = self.root / "runs" / map_id / "mapping" / "approved-scenario.json"
        path.parent.mkdir(parents=True)
        example["review"] = {"status": "approved", "digest": screen_map.scenario_digest(example)}
        path.write_text(json.dumps(example))
        targets = design.approved_screens(self.root, "android", "example.app")
        self.assertEqual([target["name"] for target in targets], ["Home", "Settings"])
        self.assertFalse(design.approved_screens(self.root, "android", "another.app"))
        _, frames, scenario = design.direct_reference(self.root / "settings.png", "Mock v1", "settings",
                                                      "android", "example.app", screen_map=path)
        self.assertEqual(list(frames), [("mapped_example", "screen_settings")])
        screen_map.validate_review(scenario)
