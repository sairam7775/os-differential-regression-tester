"""Check approved design comparison results with synthetic UI screenshots."""

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from osdiff import compare, design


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
