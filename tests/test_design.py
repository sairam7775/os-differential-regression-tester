"""Check approved design comparison results with synthetic UI screenshots."""

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageDraw

from osdiff import compare, design, installed, market, screen_map
from osdiff.report_inputs import snapshot_inputs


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

    def test_manual_png_scales_and_mixed_dimensions(self):
        folder = self.root / "exports"
        folder.mkdir()
        Image.new("RGB", (720, 1280)).save(folder / "A.png", dpi=(144, 144))
        Image.new("RGB", (720, 1452)).save(folder / "B.png")
        a, b = design.manual_images(folder)
        self.assertEqual(a["densityHint"], 320)
        self.assertEqual(b["size"], [720, 1452])
        with patch.object(design, "current_display", return_value={"size": "1080x2424", "density": "420"}):
            self.assertEqual(design.manual_density("phone", b, None)[0], 280)
            self.assertEqual(design.manual_density("phone", a, 300)[0], 300)
        (folder / "bad.png").write_bytes(b"bad")
        with self.assertRaises((OSError, ValueError)):
            design.manual_images(folder)

    def test_manual_preview_is_scaled_and_strips_metadata_without_modifying_source(self):
        from PIL.PngImagePlugin import PngInfo

        png = self.root / "preview.png"
        metadata = PngInfo()
        metadata.add_text("description", "private metadata")
        Image.new("RGB", (720, 1440), "#3067ab").save(png, pnginfo=metadata)
        original = png.read_bytes()
        image, = design.manual_images(png)
        data = design.manual_preview(png, image["referenceDigest"])
        self.assertEqual(png.read_bytes(), original)
        self.assertNotIn(b"private metadata", data)
        with Image.open(io.BytesIO(data)) as preview:
            self.assertEqual(preview.size, (440, 880))
            self.assertEqual(preview.getpixel((0, 0)), (48, 103, 171, 255))
        self.reference.save(png)
        with self.assertRaisesRegex(ValueError, "changed"):
            design.manual_preview(png, image["referenceDigest"])

    def test_manual_batch_uses_saved_captures_and_checks_identity_and_size(self):
        import hashlib
        rows = []
        for index, name in enumerate(("Home", "Settings")):
            path = self.root / f"capture-{index}.png"
            (self.reference if not index else Image.new("RGB", self.reference.size, "black")).save(path)
            rows.append({"name": name, "capture": str(path), "size": [100, 200], "capturedAt": "test",
                         "target": {"appId": "example.app", "platform": "android", "appBuild": "1", "appVersion": "1.0", "osVersion": "16"},
                         "referenceDigest": hashlib.sha256((self.root / "settings.png").read_bytes()).hexdigest(),
                         "digest": hashlib.sha256(path.read_bytes()).hexdigest(), "png": str(self.root / "settings.png")})
        def validate(batch):
            return design.manual_references(batch, "v1", "android", "example.app")
        _, frames = validate(rows)
        design.stage_manual(rows, self.output)
        staged = design.stage_references(frames, self.report)
        results = design.evaluate(self.output, self.report, "android", staged, {})
        self.assertEqual([r["comparisonStatus"] for r in results], ["PASS", "FAIL"])
        self.assertEqual([r["designFrame"]["name"] for r in results], ["Home", "Settings"])
        for change in ({"name": "home"}, {"size": [200, 300]}, {"target": {**rows[0]["target"], "appBuild": "2"}}):
            with self.assertRaises(ValueError):
                validate([rows[0], {**rows[1], **change}])
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Retake"):
            design.stage_manual(rows, self.output)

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

    def test_folder_keeps_explicit_mappings_and_reports_unreadable_or_unmapped_pngs(self):
        (self.root / "broken.png").write_bytes(b"not a png")
        self.reference.save(self.root / "unmapped.png")
        self.scenarios[0]["steps"].append({"id": "details", "type": "checkpoint"})
        self.frames[0]["checkpoint"] = "details"
        self.frames.append({"scenario": "mock", "checkpoint": "settings", "frame": "Settings", "png": "broken.png"})
        self.manifest.write_text(json.dumps({"version": 1, "revision": "Mock v1", "frames": self.frames}))

        revision, frames, issues = design.folder_references(self.root, [], self.scenarios, "android", manifest=self.manifest)
        self.assertEqual(revision, "Mock v1")
        self.assertEqual(list(frames), [("mock", "details")])
        self.assertEqual([name for name, _reason in issues], ["broken.png", "unmapped.png"])

    def test_folder_rejects_ambiguous_checkpoint_names(self):
        scenarios = [*self.scenarios, {"name": "other", "steps": [{"id": "settings", "type": "checkpoint"}]}]
        _, frames, issues = design.folder_references(self.root, [], scenarios, "android")
        self.assertFalse(frames)
        self.assertEqual(issues[0][0], "settings.png")
        self.assertIn("No unique checkpoint", issues[0][1])

    def test_folder_cli_reports_all_pngs_in_one_run_across_viewports(self):
        source = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("figma_folder_cli", source / "osdiff.py")
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        directory = self.root / "exports"
        directory.mkdir()
        for name, size in (("Settings.PNG", (240, 420)), ("home.png", (260, 440)), ("unmapped.png", (240, 420))):
            Image.new("RGB", size, "white").save(directory / name)
        (directory / "notes.txt").touch()
        scenario = self.root / "journey.json"
        scenario.write_text(json.dumps({"name": "journey", "steps": [
            {"type": "checkpoint", "id": name} for name in ("home", "settings")
        ]}))
        config = self.root / "config.json"
        config.write_text((source / "config/local-config.json").read_text())
        displays = []

        @contextmanager
        def viewport(_device, size, _density, evidence):
            displays.append(size)
            yield
            evidence["restored"] = True

        def capture(_server, _runtime, _system, _app, scenarios, output, **_kwargs):
            size = displays[-1]
            checkpoints = [step["id"] for step in scenarios[0]["steps"]]
            self.assertEqual(checkpoints, ["home"] if size == (260, 440) else ["settings"])
            for name in checkpoints:
                path = output / "journey" / name
                path.mkdir(parents=True)
                color = "black" if name == "home" else "white"
                Image.new("RGB", size, color).save(path / "screen.png")
            (output / "run-summary.json").write_text(json.dumps([
                {"scenario": "journey", "status": "passed", "checkpointsCaptured": checkpoints},
            ]))

        argv = ["osdiff", "--config", str(config), "compare-design", "--platform", "android", "--device", "test",
                "--app-id", "example.app", "--scenario", str(scenario), "--design-folder", str(directory),
                "--viewport", "match"]
        with (patch.object(sys, "argv", argv), patch.object(cli, "TOOL_ROOT", self.root),
              patch.object(cli, "start_appium", return_value=None), patch.object(cli, "_publish_dashboard"),
              patch.object(design, "android_viewport", side_effect=viewport),
              patch.object(installed, "run_preinstalled_target", side_effect=capture), redirect_stdout(io.StringIO())):
            self.assertEqual(cli.main(), 3)

        report, = self.root.glob("runs/*/report")
        self.assertEqual(set(displays), {(240, 420), (260, 440)})
        rows = json.loads((report / "comparison.json").read_text())
        self.assertEqual({row["designFrame"]["file"]: row["comparisonStatus"] for row in rows},
                         {"Settings.PNG": "PASS", "home.png": "FAIL", "unmapped.png": "INVALID"})
        self.assertEqual(len(list((report / "screen-comparisons").glob("*-comparison.png"))), 2)
        html = (report / "index.html").read_text()
        self.assertIn("download='unmapped.png'", html)
        self.assertIn("download='journey.json'", html)
        self.assertIn(scenario.read_bytes(), [path.read_bytes() for path in (report / "input-files").glob("*.json")])
        self.assertEqual(json.loads((report / "summary.json").read_text())["inputFiles"], {"attached": 4, "omitted": 0})
        pdf = (report / "test-details.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertIn(b"/EmbeddedFiles", pdf)
        self.assertEqual(pdf.count(b"/Subtype /FileAttachment"), 5)
        self.assertIn(b"test-inputs.zip", pdf)
        start = pdf.index(b"\nstream\n", pdf.index(b"/Type /EmbeddedFile")) + len(b"\nstream\n")
        end = pdf.index(b"endstream", start)
        with ZipFile(io.BytesIO(pdf[start:end])) as archive:
            for path in [scenario, *directory.glob("*.png"), directory / "Settings.PNG"]:
                self.assertEqual(archive.read(f"files/{path.relative_to(self.root).as_posix()}"), path.read_bytes())
        self.assertFalse((report.parent / ".test-inputs.zip").exists())

    def test_attachments_keep_original_paths_and_omit_known_secrets(self):
        allowed = self.root / "allowed.json"
        allowed.write_text('{"text":"${TEST_USER_PASSWORD}"}')
        secret = self.root / "secret.xlsx"
        with ZipFile(secret, "w") as workbook:
            workbook.writestr("xl/sharedStrings.xml", "<t>p&amp;ssword</t>")
        app = self.root / "test.apk"
        app.write_bytes(b"app binary")
        bundle = snapshot_inputs([allowed, secret, app], self.root / "inputs.zip", sensitive_values=["p&ssword"])
        self.assertEqual(bundle.omitted, 2)
        with ZipFile(bundle.path) as archive:
            self.assertEqual(archive.namelist(), ["files/allowed.json", "input-index.json"])
            self.assertEqual(archive.read("files/allowed.json"), allowed.read_bytes())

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
        example = screen_map.draft_scenario("example", {
            "version": 1, "appId": "example.app", "platform": "android", "screens": [
                {"title": "Home", "id": "screen_home", "match": {"fingerprint": "home"}, "path": [], "controls": [
                    {"label": "Settings", "destination": "screen_settings", "status": "mapped", "kind": "tap", "identity": "button"}]},
                {"title": "Settings", "id": "screen_settings", "match": {"fingerprint": "settings"}, "controls": [],
                 "path": [{"screen": "screen_home", "control": 0, "label": "Settings"}]},
            ]})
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
