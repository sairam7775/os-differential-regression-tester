"""Verify the shipped workbook and its dashboard and runner entry points."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

from osdiff import dashboard, installed, runner
from osdiff.scenario_file import read_scenario

ROOT = Path(__file__).resolve().parents[1]
WORKBOOK = ROOT / "scenarios/examples/mini_link_settings.xlsx"


class ExcelScenarioTests(unittest.TestCase):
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
