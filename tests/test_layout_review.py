"""Offline checks for width-normalized Figma layout evidence."""

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from osdiff import compare, design, layout_review


class LayoutReviewTests(unittest.TestCase):
    @staticmethod
    def screen(width, height, edge, panel_end, indicator):
        im = Image.new("RGB", (width, height), "white")
        im.paste("#F5F5F5", (0, 50, width, panel_end))
        side = width-2*edge
        top = (50+panel_end-side)//2
        im.paste("white", (edge, top, width-edge, top+side))
        im.paste(indicator, (10, height-80, width//3, height-77))
        im.paste("#505050", (10, height-55, width-10, height-10))
        return im

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.report = compare.prepare_report_dir(root / "report")
        self.ref = self.screen(300, 580, 50, 300, "#262626")
        self.app = self.screen(600, 1400, 30, 710, "#505050")
        self.ref.save(root / "design.png")
        self.output = root / "android"
        self.capture = self.output / "manual" / "first"
        self.capture.mkdir(parents=True)
        (self.output / "run-summary.json").write_text(json.dumps([
            {"scenario": "manual", "status": "passed", "checkpointsCaptured": ["first"]}]))
        self.frame = design._full_frame(root / "design.png", "Editor", .005, [])

    def evaluate(self, image, enabled=True):
        image.save(self.capture / "screen.png")
        frames = design.stage_references({("manual", "first"): self.frame}, self.report)
        return design.evaluate(self.output, self.report, "android", frames,
                               {"reviewLayout": enabled, "ocrLanguages": ""})[0]

    def test_unequal_sizes_normalize_width_without_pixel_verdict(self):
        row = self.evaluate(self.app)
        self.assertEqual(row["comparisonStatus"], "REVIEW")
        self.assertNotIn("changedPixelRatio", row["visual"])
        self.assertNotIn("pixelVerdict", row)
        review = row["visual"]["layoutReview"]
        features = {f["label"]: f for f in review["findings"]}
        inset = features["Inset area"]
        self.assertEqual((inset["dx"], inset["dw"], inset["dh"]), (-35, 70, 70))
        self.assertEqual(inset["appNative"][2:], [540, 540])
        self.assertIn("Left/right gaps 50/50 to 15/15 px", inset["details"])
        line = features["Indicator line"]
        self.assertEqual((line["designColor"], line["appColor"]), ("#262626", "#505050"))
        summary = compare.write_report(self.report, [row], run_details={"designReference": {"revision": "R1"}})
        self.assertEqual(summary["overallStatus"], "REVIEW")
        self.assertTrue(Path(summary["pdfReport"]).read_bytes().startswith(b"%PDF"))
        html = (self.report / "index.html").read_text()
        self.assertIn("#262626 to #505050", html)
        self.assertGreaterEqual(len(review["pages"]), 2)
        for path in review["pages"]:
            self.assertIn(path, html)
            self.assertTrue((self.report / path).is_file())
        for key, original in [("baseline", self.ref), ("candidate", self.app)]:
            with Image.open(self.report / row["images"][key]) as saved:
                self.assertEqual(saved.size, original.size)
                self.assertEqual(saved.tobytes(), original.tobytes())

    def test_strict_size_crops_and_masks_are_never_silently_overridden(self):
        self.assertEqual(self.evaluate(self.app, False)["comparisonStatus"], "INVALID")
        self.frame["ignoreRegions"] = [dict(x=0, y=0, width=10, height=10)]
        self.assertEqual(self.evaluate(self.app)["comparisonStatus"], "INVALID")
        self.frame.update(ignoreRegions=[], screenshotSize=(340, 620), crop=(20, 20, 320, 600))
        self.assertEqual(self.evaluate(self.app)["comparisonStatus"], "INVALID")

    def test_same_size_retains_pixel_score_and_respects_exclusions(self):
        changed = self.ref.copy()
        changed.paste("red", (10, 525, 290, 570))
        row = self.evaluate(changed)
        self.assertEqual(row["pixelVerdict"], "FAIL")
        self.assertIn("comparison", row["images"])
        self.assertTrue(row["visual"]["layoutReview"]["findings"])
        self.frame["ignoreRegions"] = [dict(x=0, y=520, width=300, height=60)]
        masked = self.evaluate(changed)
        self.assertEqual(masked["pixelVerdict"], "PASS")
        self.assertEqual(masked["visual"]["layoutReview"]["findings"], [])

    def test_adjacent_grid_rows_stay_in_order_on_taller_screen(self):
        images = []
        for height, first in [(600, 330), (800, 530)]:
            im = Image.new("RGB", (300, height), "white")
            for y in [first, first+65]:
                for x in (15, 85, 155, 225):
                    im.paste("blue", (x, y, x+48, y+48))
            images.append(im)
        findings = layout_review.analyze(*images)["findings"]
        self.assertEqual([row["dy"] for row in findings], [200, 200])
        self.assertTrue(all(row["category"] == "Layout" for row in findings))

    def test_tile_color_and_full_screen_color_changes(self):
        ref = Image.new("RGB", (300, 600), "white")
        app = Image.new("RGB", (300, 600), "black")
        solid, = layout_review.analyze(ref, app)["findings"]
        self.assertEqual(solid["category"], "Color")
        for x in [20, 110, 200]:
            ref.paste("#FF0000", (x, 40, x+60, 100))
        app = ref.copy()
        app.paste("#0000FF", (110, 40, 170, 100))
        row, = layout_review.analyze(ref, app)["findings"]
        self.assertEqual(row["solidSamples"][1], {"column": 2, "design": "#FF0000", "app": "#0000FF"})
        self.assertEqual(row["category"], "Color")

    def test_missing_control_has_a_pixel_closeup_without_inventing_size(self):
        app = self.ref.copy()
        app.paste("white", (0, 520, 300, 580))
        row = self.evaluate(app)
        review = row["visual"]["layoutReview"]
        self.assertTrue(review["pixelFallback"])
        finding, = review["findings"]
        self.assertEqual(finding["category"], "Pixels")
        self.assertNotIn("dw", finding)
        self.assertIn("changed pixels", finding["details"][0])

    def test_identical_and_ignored_screens_have_no_findings(self):
        self.assertEqual(layout_review.analyze(self.ref, self.ref)["findings"], [])
        app = self.ref.copy()
        app.paste("black", (0, 0, 120, 15))
        mask = Image.new("L", app.size, 255)
        mask.paste(0, (0, 0, 300, 20))
        self.assertEqual(layout_review.analyze(self.ref, app, mask, mask)["findings"], [])
