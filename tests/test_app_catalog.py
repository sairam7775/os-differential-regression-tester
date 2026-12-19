"""Check app picker metadata and fallbacks without reading a live device."""

import plistlib
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from osdiff import app_catalog


class AppCatalogTests(unittest.TestCase):
    def test_android_filters_packages_by_launcher_and_parses_paths_with_equals(self):
        results = [
            "package:/data/app/abc==/base.apk=example.baseline\npackage:/data/app/other/base.apk=example.service\n",
            "example.baseline/.Launcher\n",
        ]
        with patch.object(app_catalog, "_command_text", side_effect=results):
            self.assertEqual(app_catalog._android_packages(["adb", "-s", "test"]),
                             {"example.baseline": "/data/app/abc==/base.apk"})

    def test_android_label_uses_only_manifest_and_resources(self):
        def inspect(command, **_kwargs):
            with ZipFile(command[-1]) as archive:
                self.assertEqual(set(archive.namelist()), {"AndroidManifest.xml", "resources.arsc"})
            return b"application-label:'Test App'\n"

        with (
            patch.object(app_catalog, "_resource_entry", return_value=b"test"),
            patch.object(app_catalog, "_inspect", side_effect=inspect),
        ):
            label = app_catalog._android_label(["adb", "-s", "test"], "aapt2", "/data/app/base.apk")
        self.assertEqual(label, "Test App")

    def test_ios_grants_distinct_ids_to_matching_display_names(self):
        records = {f"com.example.{phase}": {"CFBundleDisplayName": "Smoke", "ApplicationType": "User"}
                   for phase in ("baseline", "candidate")}
        records["com.apple.Settings"] = {"CFBundleDisplayName": "Settings", "ApplicationType": "System"}
        with patch.object(app_catalog, "_inspect", side_effect=[b"plist", plistlib.dumps(records)]):
            result = app_catalog.installed_apps("ios", {"id": "test", "virtual": True})
        self.assertEqual(result, [
            {"id": "com.example.baseline", "name": "Smoke"},
            {"id": "com.example.candidate", "name": "Smoke"},
        ])

    def test_physical_ios_includes_store_apps(self):
        records = {"apps": [{"bundleIdentifier": "com.example.store", "name": "Store App"}]}
        with patch.object(app_catalog, "_xcode", return_value=(True, records, "")) as query:
            result = app_catalog.installed_apps("ios", {"id": "test", "virtual": False})
        self.assertIn("--include-default-apps", query.call_args.args[1])
        self.assertEqual(result, [{"id": "com.example.store", "name": "Store App"}])
