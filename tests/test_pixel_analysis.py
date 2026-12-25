import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from osdiff.compare import visual, _pixel_details


class PixelAnalysisTests(unittest.TestCase):
    def compare(self, a, b, **options):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a.save(root/"a.png")
            b.save(root/"b.png")
            cfg = {"ocrLanguages": "", "visualBlurRadius": 0, **options}
            return visual(root/"a.png", root/"b.png", root/"diff.png", cfg, "android",
                          comparison_out=root/"compare.png", design_reference=True)

    def test_measures_signed_shift_and_size_in_native_pixels(self):
        a = Image.new("RGB", (200, 180), "white")
        b = a.copy()
        a.paste("blue", (40, 40, 90, 70))
        b.paste("blue", (34, 48, 94, 73))
        result = self.compare(a, b)
        region = result["pixelAnalysis"]["regions"][0]
        self.assertEqual(region["estimatedGeometry"], {
            "before": [40, 40, 50, 30], "after": [34, 48, 60, 25],
            "dx": -6, "dy": 8, "dw": 10, "dh": -5})
        self.assertEqual(result["changedPixels"], 2*50*30 - 2*50*22)
        html = _pixel_details(result, {"baseline": "a.png"}, {"baseline": "Figma"})
        self.assertIn("Inspect region 1", html)
        self.assertIn("X -6, Y +8 px", html)

    def test_horizontal_shift_with_disconnected_strips(self):
        a = Image.new("RGB", (160, 110), "white")
        b = a.copy()
        a.paste("black", (35, 35, 75, 55))
        b.paste("black", (40, 35, 80, 55))
        result = self.compare(a, b)
        self.assertEqual(result["changedPixels"], 200)
        for item in result["pixelAnalysis"]["regions"]:
            self.assertEqual(item["estimatedGeometry"]["dx"], 5)
            self.assertEqual(item["estimatedGeometry"]["dw"], 0)

    def test_color_threshold_exclusions_and_remainder(self):
        a = Image.new("RGB", (240, 240), "white")
        b = a.copy()
        for i in range(8):
            b.paste("#CC3311", (10+i*25, 30, 20+i*25, 40))
        b.putpixel((0, 0), (237, 255, 255))
        metrics = self.compare(a, b, pixelThreshold=18, ignoreRegions={"android": [
            {"x": 10, "y": 30, "width": 10, "height": 10}]})
        analysis = metrics["pixelAnalysis"]
        self.assertEqual(metrics["changedPixels"], 700)
        self.assertEqual(analysis["otherChangedPixels"], 100)
        self.assertEqual(len(analysis["regions"]), 6)
        for item in analysis["regions"]:
            self.assertEqual(item["changedPixels"], 100)
            self.assertEqual(item["sample"]["after"], "#CC3311")
            self.assertNotIn("estimatedGeometry", item)

    def test_nested_groups_do_not_count_inner_pixels_twice(self):
        a = Image.new("RGB", (100, 100), "white")
        b = a.copy()
        ImageDraw.Draw(b).rectangle((10, 10, 90, 90), outline="red")
        b.putpixel((50, 50), (0, 0, 0))
        groups = self.compare(a, b)["pixelAnalysis"]["regions"]
        self.assertEqual([g["changedPixels"] for g in groups], [320, 1])
        self.assertEqual(groups[0]["sample"]["after"], "#FF0000")
        self.assertEqual(self.compare(a, a)["pixelAnalysis"]["regions"], [])

    def test_edge_match_reports_app_direction_even_for_odd_offsets(self):
        from osdiff.difference_types import classify
        a = Image.new("RGB", (100, 100), "white")
        b = a.copy()
        for image, x, y in [(a, 30, 30), (b, 37, 25)]:
            ImageDraw.Draw(image).ellipse((x, y, x+35, y+35), fill="black")
        shifts = {}
        classify(a, b, [(30, 25, 73, 66)], languages="", shifts=shifts)
        self.assertEqual((shifts[1]["dx"], shifts[1]["dy"]), (7, -5))

    def test_aligned_component_separates_movement_resize_and_content(self):
        a = Image.new("RGB", (200, 180), "white")
        b = a.copy()
        a.paste("blue", (40, 40, 90, 70))
        b.paste("blue", (34, 48, 94, 73))
        result = self.compare(a, b)
        card, = result["designComponents"]
        self.assertEqual(card["before"], [40, 40, 50, 30])
        self.assertEqual(card["after"], [34, 48, 60, 25])
        self.assertEqual([card[k] for k in ("dx", "dy", "dw", "dh")], [-6, 8, 10, -5])
        self.assertEqual(card["alignedChangedPixels"], 0)
        self.assertGreater(result["changedPixels"], 0)
        b = a.copy()
        b.paste("red", (47, 47, 57, 57))
        card, = self.compare(a, b)["designComponents"]
        self.assertEqual(card["alignedChangedPixels"], 100)
        self.assertEqual(card["alignedChangedRatio"], 100/1500)

    def test_ambiguous_and_masked_component_matches(self):
        a = Image.new("RGB", (140, 120), "white")
        b = a.copy()
        a.paste("blue", (50, 40, 70, 60))
        b.paste("blue", (35, 40, 55, 60))
        b.paste("blue", (65, 40, 85, 60))
        card, = self.compare(a, b)["designComponents"]
        self.assertNotIn("after", card)
        masked = self.compare(a, b, ignoreRegions={"android": [
            {"x": 52, "y": 45, "width": 5, "height": 5}]})
        self.assertEqual(masked["designComponents"], [])
