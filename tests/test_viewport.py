"""System UI measurement, dynamic regions and non-scoring diagnostics."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from osdiff import compare, design, difference_types, viewport


DUMP = """Display: mDisplayId=0 (organized)
    mDisplayFrame=Rect(0, 0 - 200, 400)
    InsetsSource id=1 type=statusBars frame=[0,0][200,25] visible=true flags=
    InsetsSource id=2 type=navigationBars frame=[0,380][200,400] visible=true flags=
    mSource=InsetsSource id=2 type=navigationBars frame=[0,300][200,400] visible=true
  Display: mDisplayId=2 (organized)
    mDisplayFrame=Rect(0, 0 - 200, 400)
    InsetsSource id=1 type=statusBars frame=[0,0][200,35] visible=true
"""


class ViewportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = Image.new("RGB", (200, 400), "white")
        self.b = self.a.copy()
        self.record = viewport.android_insets(DUMP, self.a.size)

    def score(self, **options):
        self.a.save(self.root / 'a.png')
        self.b.save(self.root / 'b.png')
        return compare.visual(self.root / 'a.png', self.root / 'b.png', self.root / 'diff.png',
                              {'visualBlurRadius': 0, 'ocrLanguages': '', **options}, 'android',
                              comparison_out=self.root / 'combined.png', design_reference=True,
                              capture_insets=[self.record])

    def test_default_display_and_hidden_or_invalid_bars(self):
        self.assertEqual(self.record['edges'], [0, 25, 0, 20])
        hidden = DUMP.replace('visible=true', 'visible=false')
        self.assertEqual(viewport.android_insets(hidden, self.a.size)['edges'], [0, 0, 0, 0])
        for bad in (DUMP.replace('type=statusBars', 'type=unknown'),
                    DUMP.replace('200,25', '200,250'), DUMP.replace('200, 400', '200, 500')):
            self.assertIsNone(viewport.android_insets(bad, self.a.size))
        side = DUMP.replace('[0,380][200,400]', '[180,0][200,400]')
        self.assertEqual(viewport.android_insets(side, self.a.size)['edges'], [0, 25, 20, 0])

    def test_ios_measured_in_image_pixels(self):
        png = self.root / "screen.png"
        self.a.save(png)
        driver = Mock()
        driver.execute_script.return_value = dict(left=0, top=30, width=200, height=370)
        self.assertEqual(viewport.capture(driver, 'ios', 'device', png)['edges'], [0, 30, 0, 0])
        driver.execute_script.return_value = dict(left=0, top=15, width=100, height=185)
        self.assertIsNone(viewport.capture(driver, 'ios', 'device', png))
        with patch.object(viewport.devices, 'adb_path', return_value='/adb'), patch.object(
                viewport.devices, '_run', return_value=DUMP) as run:
            self.assertEqual(viewport.capture(driver, 'android', 'device', png), self.record)
            self.assertEqual(run.call_args.args[0][1:3], ['-s', 'device'])

    def test_masked_changes_and_one_real_pixel(self):
        self.b.paste("red", (0, 0, 200, 25))
        self.b.paste("black", (0, 380, 200, 400))
        self.b.putpixel((20, 25), (0, 0, 0))
        v = self.score()
        self.assertEqual((v['fullFrame']['changedPixels'], v['changedPixels'], v['includedPixels']), (9001, 1, 71000))
        self.assertEqual(v['pixelAnalysis']['regions'][0]['bounds'], [20, 25, 21, 26])
        self.assertEqual(self.score(systemBars='include')['changedPixels'], 9001)
        self.record = None
        v = self.score()
        self.assertEqual(v['changedPixels'], 9001)
        self.assertTrue(v['comparisonArea']['notes'])

    def test_cropped_screenshot_and_union_of_different_devices(self):
        self.assertEqual(viewport.regions(self.record, self.a.size, (10, 25, 190, 380)), [])
        self.assertEqual(viewport.regions(self.record, self.a.size, (10, 12, 190, 378)),
                         [dict(x=0, y=0, width=180, height=13)])
        other = dict(self.record, edges=[0, 35, 0, 0])
        boxes, info = viewport.comparison_masks({}, 'android', [self.a.size]*2, [self.record, other])
        self.assertTrue(info['measured'])
        self.assertEqual(compare._mask_regions(Image.new("L", self.a.size, 255), boxes).histogram()[0], 55*200)

    def test_dynamic_masks_are_scoped_and_validated_before_capture(self):
        def frames():
            return {name: dict(png=Path(name), size=(200, 400), ignoreRegions=[]) for name in ('a.png','b.png')}
        batch = frames()
        box = dict(file='a.png', box=[20, 50, 35, 10])
        design.apply_comparison_options(batch, dict(dynamicRegions=[box]))
        self.assertFalse(batch['b.png']['ignoreRegions'])
        self.b.paste("black", (20, 50, 55, 60))
        v = self.score(ignoreRegions={'android': batch['a.png']['ignoreRegions']})
        self.assertEqual((v['changedPixels'], v['fullFrame']['changedPixels']), (0, 350))
        for bad in (dict(box, file='missing.png'), dict(box, box=[0, 0, 201, 1]), dict(box, box=[0, 0, 200, 102])):
            with self.assertRaises(ValueError):
                design.apply_comparison_options(frames(), dict(dynamicRegions=[bad]))
        with self.assertRaisesRegex(ValueError, "25%"):
            self.score(ignoreRegions={'android': [dict(x=0,y=70,width=200,height=90)]})

    def test_estimated_shift_does_not_erase_a_layout_regression(self):
        for y in (50, 118, 241):
            self.a.paste('green', (20, y, 156, y+33))
            self.b.paste('green', (20, y+9, 156, y+42))
        v = self.score()
        self.assertEqual(v['comparisonArea']['estimatedOffset']['dy'], 9)
        self.assertEqual(v['changedPixels'], 3*2*136*9)

    def test_texture_warning_preserves_original_image_score(self):
        for y in range(0, 400, 8):
            self.a.paste("red", (0, y, 200, y+4))
            self.b.paste("blue", (0, y+4, 200, y+8))
        result = self.score()
        self.assertIn("test photos", " ".join(result["comparisonArea"]["review"]))
        self.assertEqual(result["changedPixelRatio"], 1)

    def test_setup_signals_are_separate_and_ocr_content_is_not_stored(self):
        self.b.paste("black", (0, 0, 15, 400))
        self.b.paste("black", (185, 0, 200, 400))
        area = self.score(knownDifferences=['media'])['comparisonArea']
        self.assertEqual(len(area['review']), 2)
        difference_types._text_checks([("設定 プリンター 接続済み", None)],
                                     [("Connect printer and review app settings", None)], area)
        self.assertEqual(len(area['review']), 4)
        self.assertNotIn("Connect printer", json.dumps(area))

    def test_setup_review_preserves_pixel_verdict_and_manual_insets(self):
        png = self.root / "frame.png"
        self.a.save(png)
        summary = self.root / "run-summary.json"
        summary.write_text(json.dumps([dict(scenario='a',status='passed',checkpointsCaptured=['b'])]))
        folder = self.root / 'a' / 'b'
        folder.mkdir(parents=True)
        self.b.paste("red", (0, 0, 200, 25))
        self.b.save(folder / 'screen.png')
        (folder / 'state.json').write_text(json.dumps(dict(systemInsets=self.record)))
        frame = design._full_frame(png, 'Page', .005, [])
        out = compare.prepare_report_dir(self.root / 'report')
        rows = design.evaluate(self.root, out, 'android', design.stage_references({('a','b'):frame},out),
                               dict(knownDifferences=['theme']))
        self.assertEqual((rows[0]['comparisonStatus'], rows[0]['pixelVerdict']), ('REVIEW', 'PASS'))
        summary = compare.write_report(out, rows, run_details={'designReference': {'revision': 'Test'}})
        self.assertEqual(summary['overallStatus'], 'REVIEW')
        self.assertIn('Full frame', (out/'index.html').read_text())
        self.assertIn('top 25', (out/'index.html').read_text())

        # A change inside the scored area must surface in the report headline.
        self.b.paste("red", (0, 25, 200, 100))
        self.b.save(folder / 'screen.png')
        out = compare.prepare_report_dir(self.root / 'failed-report')
        rows = design.evaluate(self.root, out, 'android', design.stage_references({('a','b'):frame},out),
                               dict(knownDifferences=['theme']))
        row = rows[0]
        self.assertEqual((row['pixelVerdict'], row['comparisonStatus'], row['riskScore'], row['severity']),
                         ('FAIL', 'FAIL', 70, 'High'))
        self.assertTrue(any('theme' in reason.lower() for reason in row['reasons']))
        summary = compare.write_report(out, rows, run_details={'designReference': {'revision': 'Test'}})
        self.assertEqual((summary['overallStatus'], summary['highRisk']), ('FAIL', 1))
