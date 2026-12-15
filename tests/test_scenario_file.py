"""Verify the shipped workbook and its dashboard and runner entry points."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from PIL import Image

from osdiff import dashboard, design, installed, runner, screen_map
from osdiff.mapped_workbook import export_workbook
from osdiff.scenario_file import read_scenario, validate_artifact_paths

ROOT = Path(__file__).resolve().parents[1]
WORKBOOK = ROOT / "scenarios/examples/mini_link_settings.xlsx"


class ExcelScenarioTests(unittest.TestCase):
    def test_checkpoint_id_can_be_shared_by_nonoverlapping_platforms(self):
        validate_artifact_paths([{"name": "journey", "steps": [
            {"type": "checkpoint", "id": "home", "platforms": ["android"]},
            {"type": "checkpoint", "id": "home", "platforms": ["ios"]},
        ]}])

    def test_mapped_export_preserves_approval_and_extra_checks_in_a_multi_file_run(self):
        mapping = {"version": 1, "platform": "android", "appId": "example.baseline", "coverageStatus": "PARTIAL",
                   "screens": [{"id": "screen_0001", "controls": [], "path": [], "title": "Home"}]}
        draft = screen_map.draft_scenario("synthetic", mapping)
        approved = {**draft, "review": {"status": "approved", "digest": screen_map.scenario_digest(draft)}}
        with tempfile.TemporaryDirectory() as out:
            path = Path(out) / "mapped.xlsx"
            path.write_bytes(export_workbook(draft))
            with self.assertRaisesRegex(ValueError, "approval"):
                read_scenario(path)
            path.write_bytes(export_workbook(approved))
            book = load_workbook(path)
            book["Extra checks"].append(["screen_0001", "displayed", "id", "${APP_ID}:id/home"])
            book.save(path)
            book.close()
            mapped, manual = installed.load_scenarios([path, WORKBOOK], "android")
            screen_map.validate_review(mapped)
            self.assertEqual(mapped, approved)
            self.assertEqual(manual["name"], "mini_link_settings")
            bound = installed._bind_app(mapped, "example.candidate")
            self.assertEqual(bound.workbook_assertions["screen_0001"][0]["locator"]["value"], "example.candidate:id/home")
            book = load_workbook(path)
            book["_Reviewed map"]["A1"] = book["_Reviewed map"]["A1"].value.replace('"Home"', '"Edited"')
            book.save(path)
            book.close()
            with self.assertRaisesRegex(ValueError, "approval"):
                read_scenario(path)

    def test_template_dropdowns_and_comparison_steps(self):
        book = load_workbook(WORKBOOK)
        validations = book["Scenario"].data_validations.dataValidation
        self.assertEqual([str(entry.sqref) for entry in validations], ["B3", "A7:A206", "C7:C206"])
        book.close()
        scenario, = installed.load_scenarios([WORKBOOK], "android")
        self.assertEqual([(step["type"], step.get("id")) for step in scenario["steps"]],
                         [("checkpoint", "home"), ("tap", None), ("checkpoint", "settings")])
        self.assertEqual(scenario["steps"][1]["locator"]["value"], "com.fujifilm.instaxminiLink:id/settings_top")
        with tempfile.TemporaryDirectory() as out, patch.object(runner, "run_scenario", return_value={}) as execute:
            runner.run_target("", {}, "android", [WORKBOOK], Path(out))
            self.assertEqual(execute.call_args.args[3], scenario)

    def test_dashboard_accepts_workbook(self):
        spec = {"mode": "compare-installed", "platform": "android", "device": "test-device",
                "baselineAppId": "org.example.baseline", "candidateAppId": "org.example.candidate",
                "scenarios": [str(WORKBOOK.relative_to(ROOT))]}
        available = {"android": {"supported": True, "devices": [{"id": "test-device", "virtual": True}]}}
        _, args, _ = dashboard.build_job(spec, available, {}, ROOT)
        self.assertIn(str(WORKBOOK), args)

    def test_bad_locator_and_formula_report_excel_row(self):
        with tempfile.TemporaryDirectory() as out:
            path = Path(out) / "edited.xlsx"
            book = load_workbook(WORKBOOK)
            sheet = book["Scenario"]
            sheet["D8"] = None
            book.save(path)
            with self.assertRaisesRegex(ValueError, "Scenario row 8.*locator"):
                read_scenario(path)
            sheet["D8"] = "=1+1"
            book.save(path)
            with self.assertRaisesRegex(ValueError, "Scenario row 8.*plain values"):
                read_scenario(path)
            book.close()

    def test_figma_png_is_optional_and_only_accepted_on_checkpoints(self):
        with tempfile.TemporaryDirectory() as out:
            path = Path(out) / "edited.xlsx"
            book = load_workbook(WORKBOOK)
            sheet = book["Scenario"]
            self.assertEqual(sheet["G6"].value, "Figma PNG")
            self.assertNotIn("workbookFigmaPngs", read_scenario(WORKBOOK))
            sheet["G8"] = "wrong-row.png"
            book.save(path)
            with self.assertRaisesRegex(ValueError, "Scenario row 8.*checkpoint action"):
                read_scenario(path)
            sheet.delete_cols(7)
            book.save(path)
            self.assertEqual(read_scenario(path), read_scenario(WORKBOOK))
            book.close()

    def test_excel_figma_references_build_dashboard_job_without_manifest(self):
        with tempfile.TemporaryDirectory() as out:
            root = Path(out).resolve()
            path = root / "scenario.xlsx"
            book = load_workbook(WORKBOOK)
            book["Scenario"]["G9"] = "Figma designs/light_mode_selected.png"
            book.save(path)
            book.close()
            png = root / "Figma designs" / "light_mode_selected.png"
            png.parent.mkdir()
            scenarios = installed.load_scenarios([path], "android")
            with self.assertRaisesRegex(ValueError, "settings.*file was not found"):
                design.procedure_references([path], scenarios, "android")
            Image.new("RGB", (40, 80), "white").save(png)
            label, frames = design.procedure_references([path], scenarios, "android", revision="Light theme v1")
            self.assertEqual(label, "Light theme v1")
            self.assertEqual(list(frames), [("mini_link_settings", "settings")])
            self.assertEqual(frames["mini_link_settings", "settings"]["png"], png)
            self.assertEqual(frames["mini_link_settings", "settings"]["screenshotSize"], (40, 80))
            spec = {"mode": "compare-design", "platform": "android", "device": "test-device",
                    "baselineAppId": "example.app", "scenarios": [path.name], "designRevision": label}
            available = {"android": {"supported": True, "devices": [{"id": "test-device", "virtual": True}]}}
            _, args, _ = dashboard.build_job(spec, available, {}, root)
            self.assertNotIn("--design-manifest", args)
            self.assertEqual(args[-2:], ["--design-revision", label])
