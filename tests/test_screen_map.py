"""Exercise reviewed discovery with deterministic native hierarchy and driver fixtures."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch
from xml.etree import ElementTree as ET

from PIL import Image
from selenium.common.exceptions import NoAlertPresentException

from osdiff import live_screen_map, mini_link, runner, screen_map


class AndroidApp:
    def __init__(self, app_id="example.baseline", *, mismatched_destination=False):
        self.app_id = app_id
        self.screen = "home"
        self.current_package = app_id
        self.current_activity = ".MainActivity"
        self.clicked = []
        self.mismatched_destination = mismatched_destination

    def query_app_state(self, app_id):
        return 4 if self.current_package == app_id else 1

    def is_locked(self):
        return False

    def terminate_app(self, _app_id):
        self.current_package = None
        return True

    def activate_app(self, app_id):
        self.current_package = app_id
        self.screen = "home"

    @property
    def page_source(self):
        doc = ET.Element("hierarchy")
        root = ET.SubElement(doc, "node", {
            "package": self.app_id, "class": "android.widget.FrameLayout", "bounds": "[0,0][100,100]",
        })
        ET.SubElement(root, "node", {
            "package": self.app_id, "class": "android.widget.TextView", "text": "Fixture app title",
            "bounds": "[0,0][100,10]",
        })
        ET.SubElement(root, "node", {
            "package": self.app_id, "class": "android.widget.TextView", "text": self.screen.title(),
            "resource-id": self.app_id + ":id/" + self.screen + "Title", "bounds": "[0,0][100,20]",
        })
        rows = {"home": [("navigation", "Print"), ("navigation", "Settings"), ("help", "Help"), ("icon", "?")],
                "settings": [("back", "Back")], "help": [("back", "Back")]}
        for control_id, text in rows[self.screen]:
            ET.SubElement(root, "node", {
                "package": self.app_id, "class": "android.widget.Button", "text": text,
                "resource-id": self.app_id + ":id/" + control_id, "enabled": "true", "clickable": "true",
                "bounds": "[0,20][100,50]",
            })
        return ET.tostring(doc, encoding="unicode")

    def find_elements(self, strategy, value):
        return [FixtureElement(self, node.attrib) for node in ET.fromstring(self.page_source).iter("node")
                if (strategy == "id" and node.get("resource-id") == value)
                or (strategy == "accessibility id" and node.get("content-desc") == value)]

    def get_window_size(self):
        return {"width": 100, "height": 100}

    def save_screenshot(self, path):
        Image.new("RGB", (100, 100)).save(path)
        return True


class FixtureElement:
    def __init__(self, app, attrs):
        self.app = app
        self.attrs = attrs

    def get_attribute(self, name):
        if name in {"resource-id", "content-desc"} and not self.attrs.get(name):
            return "null"
        return self.attrs.get(name)

    def is_displayed(self):
        return True

    def is_enabled(self):
        return True

    def click(self):
        label = self.attrs["text"]
        self.app.clicked.append(label)
        if label == "Settings" and self.app.mismatched_destination:
            self.app.screen = "help"
        else:
            self.app.screen = {"Settings": "settings", "Help": "help", "Back": "home"}[label]


class SlowLaunchApp(AndroidApp):
    def activate_app(self, app_id):
        super().activate_app(app_id)
        self.current_activity = ".SplashActivity"
        self.splash_reads = 2

    @property
    def page_source(self):
        if self.splash_reads:
            self.splash_reads -= 1
            return f'<hierarchy><node package="{self.app_id}" class="android.widget.ImageView"/></hierarchy>'
        self.current_activity = ".MainActivity"
        return super().page_source


class PagerApp(AndroidApp):
    def activate_app(self, app_id):
        super().activate_app(app_id)
        self.page = 1

    @property
    def page_source(self):
        if self.screen != "home":
            return super().page_source
        return (
            f'<hierarchy><node package="{self.app_id}" class="androidx.viewpager.widget.ViewPager" '
            f'resource-id="{self.app_id}:id/helpPager" scrollable="true" bounds="[10,35][90,95]">'
            f'<node package="{self.app_id}" class="android.widget.TextView" text="Guide {self.page}"/>'
            '</node></hierarchy>'
        )

    def swipe(self, start_x, start_y, end_x, end_y, _duration):
        self.clicked.append((start_x, start_y, end_x, end_y))
        if start_y == end_y:
            self.page = min(3, max(1, self.page + (1 if start_x > end_x else -1)))


class ScreenMapTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.cfg = {"settleSeconds": 0, "safeMode": False}

    def map(self, driver, **limits):
        return screen_map.crawl(driver, "android", driver.app_id, self.root, {**self.cfg, **limits},
                                progress=lambda _message: None)

    def test_crawl_recaptures_launch_screen_after_late_content_settles(self):
        class LateHome(AndroidApp):
            settled = False

            @property
            def page_source(self):
                xml = super().page_source
                if self.screen == "home" and not self.settled:
                    return xml.replace('text="Home"', 'text="Loading Home"')
                return xml

            def save_screenshot(self, path):
                if self.screen == "home":
                    self.settled = True
                return super().save_screenshot(path)

        graph = self.map(LateHome())
        self.assertIsNone(graph["error"])
        self.assertEqual({screen["title"] for screen in graph["screens"]}, {"Home", "Settings", "Help"})

    def test_square_link_home_rotates_but_settings_and_external_routes_stay_guarded(self):
        import json
        cfg = json.loads((Path(__file__).parents[1] / "config/local-config.json").read_text())["crawler"]
        cfg["settleSeconds"] = 0

        class Square(AndroidApp):
            page = 0
            extra = ""

            @property
            def page_source(self):
                self.page += 1
                if self.screen == "home":
                    content = (
                        '<node class="android.widget.TextView" text="Home"/>'
                        '<node resource-id="APP:id/btnSettings" clickable="true" bounds="[0,0][50,50]" text="Settings"/>'
                        '<node resource-id="APP:id/btnNotification" clickable="true" bounds="[50,0][100,50]" text=""/>'
                        '<node resource-id="APP:id/viewPager" class="androidx.viewpager.widget.ViewPager" scrollable="true" bounds="[0,0][100,100]">'
                        f'<node text="Banner {self.page}" clickable="true" bounds="[0,0][50,50]"/></node>'
                        f'<node class="android.widget.TextView" resource-id="APP:id/txtViewPagerTitle" text="Caption {self.page}"/>'
                        + self.extra
                    )
                elif self.screen == "notifications":
                    content = (
                        '<node class="android.widget.TextView" text="Notifications"/>'
                        '<node resource-id="APP:id/ivBack" clickable="true" bounds="[0,0][50,50]" text=""/>'
                    )
                else:
                    content = (
                        '<node class="android.widget.TextView" text="Settings"/>'
                        '<node resource-id="APP:id/titleBackButton" clickable="true" bounds="[0,0][50,50]" text=""/>'
                        '<node resource-id="APP:id/btnFaq" text="FAQ" clickable="true" bounds="[0,50][50,100]"/>'
                    )
                return ('<hierarchy><node package="APP">' + content + '</node></hierarchy>').replace("APP", self.app_id)

            def find_elements(self, strategy, value):
                matches = super().find_elements(strategy, value)
                if value.endswith(("titleBackButton", "ivBack", "btnNotification")):
                    target = "notifications" if value.endswith("btnNotification") else "home"
                    for element in matches:
                        element.click = lambda: setattr(self, "screen", target)
                return matches

        driver = Square("com.fujifilm.instaxSquareLink")
        driver.current_activity = "com.fujifilm.instaxsquarelink.ui.topscreen.TopScreenActivity"
        mapper = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, cfg,
                                               (), (), lambda _: None, None)
        graph = mapper.run()
        self.assertIsNone(graph["error"])
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(driver.clicked, ["Settings"])
        self.assertEqual(driver.screen, "home")
        self.assertEqual([s["title"] for s in graph["screens"]], ["Home", "Settings", "Notifications"])
        self.assertEqual(graph["coverageStatus"], "PARTIAL")
        self.assertFalse(graph["replayVerified"])
        self.assertTrue(all(c["status"] == "blocked" for c in graph["screens"][0]["controls"][2:]))
        self.assertIn("external", graph["screens"][1]["controls"][1]["reason"])
        before = mapper._snapshot("Home")
        driver.extra = '<node class="android.widget.TextView" text="Different screen"/>'
        self.assertNotEqual(before.fingerprint, mapper._snapshot("Home").fingerprint)
        driver.extra = ""
        # A launch-based comparison must still see the changing banner.
        policy = screen_map._app_policy(cfg, driver.app_id)
        def replay_snapshot():
            return screen_map.snapshot(driver, "android", driver.app_id, policy, ())
        self.assertNotEqual(replay_snapshot().fingerprint, replay_snapshot().fingerprint)
        driver.current_activity = ".GuideActivity"
        self.assertNotEqual(mapper._snapshot("A").fingerprint, mapper._snapshot("B").fingerprint)

    def test_keep_open_scroll_returns_to_settings_without_exiting_the_start_screen(self):
        class Settings(AndroidApp):
            scrolled = False

            @property
            def page_source(self):
                root = ET.fromstring(super().page_source)
                root[0].set("scrollable", "true")
                root[0].set("resource-id", self.app_id + ":id/scrollView")
                if self.scrolled:
                    root[0][1].set("text", "Version")
                return ET.tostring(root, encoding="unicode")

            def swipe(self, x, y, end_x, end_y, duration):
                self.scrolled = y > end_y
                self.clicked.append("down" if self.scrolled else "up")

        driver = Settings()
        driver.screen = "settings"
        mapper = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                               (), (), lambda _: None, None)
        graph = mapper.run()
        self.assertEqual(driver.clicked, ["down", "down", "up"])
        self.assertEqual(graph["transitions"][-1]["to"], "screen_0001")
        self.assertIsNone(graph["stopReason"])
        driver.clicked.clear()
        mapper = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                               {**self.cfg, "screenMapStaticDocuments": {driver.app_id: ["Settings"]}},
                                               (), (), lambda _: None, None)
        graph = mapper.run()
        self.assertEqual(driver.clicked, [])
        self.assertEqual(graph["screens"][0]["controls"][0]["status"], "unexplored")
        self.assertIn("document", graph["screens"][0]["controls"][0]["reason"])

    def test_keep_open_skip_survives_scroll_in_the_same_menu(self):
        class Menu(AndroidApp):
            scrolled = False

            @property
            def page_source(self):
                doc = ET.fromstring(super().page_source)
                row = doc[0]
                if self.screen == "home":
                    row.set("scrollable", "true")
                    row.set("resource-id", self.app_id + ":id/menu")
                    if self.scrolled:
                        row[1].set("text", "Version")
                elif self.screen == "settings":
                    ET.SubElement(row, "node", {"class": "android.widget.TextView", "text": "Privacy policy"})
                    ET.SubElement(row, "node", {"class": "android.widget.RadioButton", "text": "I agree",
                                                "clickable": "true", "bounds": "[0,0][50,50]"})
                return ET.tostring(doc, encoding="unicode")

            def swipe(self, x, y, end_x, end_y, duration):
                self.scrolled = y > end_y

        driver = Menu()
        prompts = []

        def skip(message, route, can_skip):
            prompts.append(route)
            driver.screen = "home"
            return False

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                               (), (), lambda _: None, skip).run()
        self.assertEqual(prompts, ["Current screen → Settings"])
        self.assertEqual(driver.clicked.count("Settings"), 1)
        self.assertIn("Help", driver.clicked)
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(graph["coverageStatus"], "PARTIAL")

    def test_mini_link_menu_scope_and_live_recheck(self):
        driver = AndroidApp(mini_link.PACKAGE)
        driver.current_activity = mini_link.HOME
        app = driver.app_id
        source = f"""<hierarchy>
          <node package="{app}" class="android.view.ViewGroup" clickable="true" enabled="true"
                resource-id="{app}:id/layoutEditablePrint" bounds="[0,0][50,50]">
            <node package="{app}" class="android.widget.ImageView" resource-id="{app}:id/buttonEditablePrint"/>
            <node package="{app}" class="android.widget.TextView" resource-id="{app}:id/textEditablePrint"
                  text="Editable Print"/>
          </node>
          <node package="{app}" class="android.widget.ImageView" resource-id="{app}:id/buttonPrint"
                clickable="true" enabled="true" bounds="[50,0][100,50]"/>
        </hierarchy>"""
        mapper = live_screen_map.OpenScreenMap(driver, "android", app, self.root, self.cfg, (), (), print, None)
        with patch.object(AndroidApp, "page_source", new_callable=PropertyMock, return_value=source) as xml:
            state = screen_map.snapshot(driver, "android", app, mapper.cfg, ())
            tile, send = state.controls
            self.assertEqual(tile["menuDestination"], mini_link.PRINT_MENU)
            self.assertEqual(send["status"], "blocked")
            normal = screen_map.snapshot(driver, "android", app, self.cfg, ())
            self.assertTrue(all(c["status"] == "blocked" for c in normal.controls))
            restricted = {**mapper.cfg, "denyKeywords": ["editable"]}
            self.assertEqual(screen_map.snapshot(driver, "android", app, restricted, ()).controls[0]["status"], "blocked")
            with self.assertRaises(screen_map.MappingBlocked):
                screen_map._capture_destination(driver, "android", app, mapper.cfg, (), (), self.root / "wrong.png",
                                                state, {}, after_navigation=True, expected_activity=mini_link.PRINT_MENU)
            self.assertFalse((self.root / "wrong.png").exists())
            driver.current_activity = ".AnotherActivity"
            self.assertEqual(screen_map.snapshot(driver, "android", app, mapper.cfg, ()).controls[0]["status"], "blocked")
            driver.current_activity = mini_link.HOME
            for unsafe in (source.replace("Editable Print", "Print now"),
                           source.replace("textEditablePrint", "textDelete"),
                           source.replace('class="android.widget.TextView"', 'class="android.widget.TextView" clickable="true"'),
                           source.replace('enabled="true"', 'enabled="false"')):
                xml.return_value = unsafe
                self.assertEqual(screen_map.snapshot(driver, "android", app, mapper.cfg, ()).controls[0]["status"], "blocked")
                with self.assertRaises(screen_map.MappingBlocked):
                    screen_map._move(driver, "android", app, state, tile, mapper.cfg)
            self.assertFalse(driver.clicked)

    def test_mini_link_menu_backtracks_and_does_not_start_workflow(self):
        class Link(AndroidApp):
            def __init__(self):
                super().__init__(mini_link.PACKAGE)
                self.current_activity = mini_link.HOME
                self.stack = []

            @property
            def page_source(self):
                root = ET.Element("hierarchy")
                app = self.app_id
                def tile(name, role, caption, ids):
                    node = ET.SubElement(root, "node", {
                        "package": app, "class": role, "resource-id": f"{app}:id/{name}",
                        "clickable": "true", "enabled": "true", "bounds": "[0,0][100,50]"})
                    for rid in ids:
                        ET.SubElement(node, "node", {"package": app, "class": "android.widget.ImageView",
                                                     "resource-id": f"{app}:id/{rid}"})
                    if ids:
                        node[-1].set("text", caption)
                        node[-1].set("class", "android.widget.TextView")
                if self.current_activity == mini_link.HOME:
                    for name in ("Camera", "Simulation"):
                        tile("layout" + name, "android.view.ViewGroup", name, ["button" + name, "text" + name])
                elif self.current_activity == mini_link.CAMERA_MENU:
                    tile("cvMatchTest", "android.widget.FrameLayout", "Match Test", ["imageViewMatchTest", "hi"])
                    tile("cvInstaxCamera", "android.widget.FrameLayout", "instax Camera", ["imageViewInstaxCamera"])
                else:
                    tile("settings", "android.widget.Button", "", [])
                return ET.tostring(root, encoding="unicode")

            def find_elements(self, strategy, value):
                elements = super().find_elements(strategy, value)
                def click():
                    name = value.split("/")[-1]
                    self.clicked.append(name)
                    self.stack.append(self.current_activity)
                    self.current_activity = {"layoutCamera": mini_link.CAMERA_MENU, "cvMatchTest": mini_link.MATCH,
                                             "layoutSimulation": mini_link.SIMULATION}[name]
                for element in elements:
                    element.click = click
                return elements

            def back(self):
                self.current_activity = self.stack.pop()

        driver = Link()
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                             (), (), lambda _: None, None).run()
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(driver.clicked, ["layoutCamera", "cvMatchTest", "layoutSimulation"])
        self.assertEqual(driver.current_activity, mini_link.HOME)
        self.assertEqual([s["title"] for s in graph["screens"][1:]], ["Camera", "Match Test", "Simulation"])
        self.assertEqual([t["to"] for t in graph["transitions"] if t["label"] == "Android Back"],
                         ["screen_0002", "screen_0001", "screen_0001"])
        self.assertEqual(live_screen_map._assisted_route(graph["screens"][1]["controls"][1]), "camera or photo booth")

    def test_assistance_does_not_suggest_actions_or_unavailable_controls(self):
        self.assertEqual(screen_map._assisted_topic("Print settings"), "Bluetooth or printer settings")
        self.assertIsNone(screen_map._assisted_topic("buttonPrint"))
        for attrs in [
            {"text": "Pair Bluetooth device"}, {"text": "Enable Bluetooth"}, {"text": "Print via Bluetooth"},
            {"text": "Take a photo with camera"}, {"text": "Camera", "enabled": "false"},
            {"text": "Camera", "bounds": ""}, {"text": "Camera", "resource-id": "btnDelete"},
            {"text": "Bluetooth settings", "content-desc": "Connect Bluetooth device"},
            {"text": "購入", "resource-id": "btnCamera"},
        ]:
            with self.subTest(attrs=attrs):
                control = screen_map._control("android", {"bounds": "[0,0][40,40]", **attrs}, "tap", {"assistMapping": True}, [])
                self.assertIsNone(live_screen_map._assisted_route(control))
        for child in ("Delete", "Bluetooth unpairing", "写真を撮影", "Disconnect", "シャッター"):
            parent = screen_map._control("android", {"text": "Camera", "bounds": "[0,0][40,40]"},
                                         "tap", {"assistMapping": True}, [], descendants=[child])
            self.assertIsNone(live_screen_map._assisted_route(parent))

    def test_assisted_revisit_records_actual_return_path(self):
        class Camera(AndroidApp):
            @property
            def page_source(self):
                xml = super().page_source
                if self.screen == "home":
                    return xml.replace("Print", "Camera").replace("Settings", "Delete").replace("Help", "Delete")
                return xml

        driver = Camera()
        states = iter(["settings", "help", "settings", "home"])

        def navigate(*args):
            driver.screen = next(states)
            return True

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, navigate).run()
        self.assertEqual(driver.clicked, [])
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(graph["assistedScreens"], 2)
        from io import BytesIO
        from openpyxl import load_workbook
        from osdiff.mapped_workbook import export_workbook
        workbook = load_workbook(BytesIO(export_workbook(screen_map.draft_scenario("review", graph))))
        self.assertEqual(workbook["Mapped steps"]["B3"].value, "Opened manually")
        self.assertEqual(workbook["Navigation history"]["C5"].value, "Manual return")
        self.assertEqual(workbook["Navigation history"]["B5"].value, "screen_0002")
        workbook.close()
        self.assertEqual([(edge["from"], edge["to"]) for edge in graph["transitions"]],
                         [("screen_0001", "screen_0002"), ("screen_0002", "screen_0003"),
                          ("screen_0003", "screen_0002"), ("screen_0002", "screen_0001")])

    def test_automatic_route_revisiting_manual_screen_requests_a_manual_return(self):
        class SharedTarget(AndroidApp):
            @property
            def page_source(self):
                return super().page_source.replace('text="Print"', 'text="Camera"').replace(
                    'text="Settings" resource-id="example.baseline:id/navigation"', 'text="Delete"')

        driver = SharedTarget()
        prompts = []

        def respond(message, route, can_skip):
            prompts.append(message)
            driver.screen = "help" if len(prompts) == 1 else "home"
            return True

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, respond).run()
        self.assertEqual(driver.clicked, ["Help"])
        self.assertEqual(len(prompts), 3)
        self.assertEqual(graph["transitions"][-1]["label"], "Manual return")
        self.assertIsNone(graph["stopReason"])

    def test_assisted_capture_rechecks_late_permission_without_a_skip(self):
        class LatePrompt(AndroidApp):
            pending = False

            @property
            def page_source(self):
                xml = super().page_source
                if self.pending:
                    return xml.replace("</hierarchy>", '<node package="com.android.permissioncontroller"/></hierarchy>')
                if self.screen == "home":
                    return xml.replace("Print", "Camera").replace("Settings", "Delete").replace("Help", "Delete")
                return xml

            def save_screenshot(self, path):
                if self.screen == "help" and not prompts[-1][0].startswith("A permission"):
                    self.pending = True
                return super().save_screenshot(path)

        driver = LatePrompt()
        prompts = []

        def respond(message, route, can_skip):
            prompts.append((message, can_skip))
            driver.pending = False
            driver.screen = ["settings", "help", "help", "home"][len(prompts)-1]
            return True

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, respond).run()
        self.assertEqual([skip for _, skip in prompts], [True, False, False, False])
        self.assertIn("test content", prompts[2][0])
        self.assertIn("Skip this route", prompts[0][0])
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(graph["assistedScreens"], 2)

    def test_assisted_back_to_home_does_not_map_bluetooth_to_home(self):
        class Settings(AndroidApp):
            @property
            def page_source(self):
                xml = super().page_source
                if self.screen == "settings":
                    return xml.replace('text="Back"', 'text="Bluetooth settings"').replace(":id/back", ":id/bluetooth")
                return xml

        driver = Settings()
        states = iter(["home", "settings", "home"])

        def respond(*args):
            driver.screen = next(states)
            return True

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, respond).run()
        control = graph["screens"][1]["controls"][0]
        self.assertEqual(control["status"], "blocked")
        self.assertNotIn("destination", control)
        self.assertFalse(any("Bluetooth" in edge["label"] for edge in graph["transitions"]))
        self.assertIsNone(graph["stopReason"])
        self.assertIn("Help", driver.clicked)

    def test_remaining_assisted_control_resumes_menu_after_automatic_jump(self):
        class Menu(AndroidApp):
            @property
            def page_source(self):
                xml = super().page_source
                if self.screen == "settings":
                    return xml.replace('text="Back"', 'text="About"').replace(":id/back", ":id/details").replace(
                        "</hierarchy>", '<node package="example.baseline" class="android.widget.Button" '
                        'text="Bluetooth settings" clickable="true" bounds="[0,60][100,80]"/></hierarchy>')
                if self.screen == "home":
                    return xml.replace('text="Help"', 'text="Delete"')
                return xml

            def find_elements(self, strategy, value):
                elements = super().find_elements(strategy, value)
                if self.screen == "settings":
                    for element in elements:
                        element.click = self.about
                return elements

            def about(self):
                self.clicked.append("About")
                self.screen = "help"

        driver = Menu()
        prompt = Mock(return_value=False)
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, prompt).run()
        self.assertEqual(driver.clicked, ["Settings", "About", "Back", "Settings"])
        self.assertIn("Bluetooth settings", prompt.call_args_list[0].args[0])
        self.assertEqual(graph["screens"][1]["controls"][1]["reason"], "Operator skipped assisted navigation")

    def test_assisted_camera_records_two_app_screens_without_automatic_taps(self):
        class Camera(AndroidApp):
            @property
            def page_source(self):
                return super().page_source.replace('text="Print"', 'text="INSTAX Camera"').replace(
                    'text="Settings" resource-id="example.baseline:id/navigation"', 'text="Delete"').replace(
                    'text="Help" resource-id="example.baseline:id/help"', 'text="Delete"')

        driver = Camera()
        prompts = []

        def respond(message, route, can_skip):
            prompts.append((message, can_skip))
            driver.screen = ["settings", "help", "home"][len(prompts)-1]
            return True

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, respond).run()
        self.assertEqual(driver.clicked, [])
        self.assertEqual(graph["assistedScreens"], 2)
        self.assertEqual([skip for _, skip in prompts], [True, False, False])
        self.assertEqual(graph["transitions"][-1]["to"], "screen_0001")
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(graph["coverageStatus"], "PARTIAL")
        self.assertEqual(screen_map.draft_scenario("assisted", graph)["steps"], [])
        self.assertTrue(all((self.root / s["capture"]).exists() for s in graph["screens"]))

    def test_assisted_bluetooth_skips_external_ui_and_verifies_source(self):
        class Settings(AndroidApp):
            @property
            def page_source(self):
                return super().page_source.replace('text="Print"', 'text="Bluetooth settings"')

        driver = Settings()
        prompts = []

        def respond(message, route, can_skip):
            prompts.append(message)
            driver.current_package = "com.android.settings" if len(prompts) == 1 else driver.app_id
            return True

        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root,
                                             {**self.cfg, "assistMapping": True}, (), (), lambda _: None, respond).run()
        self.assertEqual(driver.clicked, ["Settings", "Back", "Help", "Back"])
        self.assertIn("Bluetooth settings", prompts[0])
        self.assertIn("foreground", prompts[1])
        self.assertEqual(len(graph["screens"]), 3)
        self.assertEqual(graph["assistedScreens"], 0)
        self.assertEqual(graph["screens"][0]["controls"][0]["status"], "blocked")
        self.assertIsNone(graph["stopReason"])

    def test_assisted_routes_are_optional_and_do_not_prompt_for_destructive_controls(self):
        control = {"kind": "tap", "status": "blocked", "reason": "Action is excluded by the navigation policy"}
        for label in ("Bluetooth settings", "${APP_ID}:id/btnInstaxCamera", "Select photos", "カメラ"):
            self.assertTrue(live_screen_map._assisted_route(dict(control, label=label)))
        for label in ("Delete camera photos", "Buy", "Unpair Bluetooth", "Shutter", "Print",
                      "Buy instax camera", "Save to album", "Bluetooth unpairing", "写真を撮影", "カメラで印刷"):
            self.assertIsNone(live_screen_map._assisted_route(dict(control, label=label)))
        driver = AndroidApp()
        prompt = Mock()
        with patch.object(type(driver), "page_source", new_callable=PropertyMock,
                          return_value=driver.page_source.replace("Print", "Camera").replace("Settings", "Delete").replace("Help", "Delete")):
            live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                          (), (), lambda _: None, prompt).run()
        prompt.assert_not_called()

    def test_keep_open_follows_back_controls_without_app_relaunch(self):
        driver = AndroidApp()
        with patch.object(driver, "terminate_app") as close, patch.object(driver, "activate_app") as launch:
            graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                                 (), (), lambda _: None, None).run()
        self.assertEqual({entry["title"] for entry in graph["screens"]}, {"Home", "Settings", "Help"})
        self.assertEqual(driver.clicked, ["Settings", "Back", "Help", "Back"])
        close.assert_not_called()
        launch.assert_not_called()
        self.assertIsNone(graph["stopReason"])
        self.assertFalse(graph["replayVerified"])
        draft = screen_map.draft_scenario("keep-open", graph)
        self.assertEqual(draft["steps"], [])
        with self.assertRaisesRegex(ValueError, "cannot be replayed"):
            screen_map.validate_review(draft)

    def test_keep_open_rechecks_a_pending_choice_and_saves_progress_on_stop(self):
        class WithChoice(AndroidApp):
            @property
            def page_source(self):
                root = ET.fromstring(super().page_source)
                if self.screen == "settings":
                    ET.SubElement(root[0], "node", {"class": "android.widget.TextView", "text": "Set location"})
                    ET.SubElement(root[0], "node", {"class": "android.widget.RadioButton", "text": "Region A"})
                    ET.SubElement(root[0], "node", {"class": "android.widget.Button", "text": "Next"})
                return ET.tostring(root, encoding="unicode")

        driver = WithChoice()
        prompt = Mock(side_effect=[True, screen_map.MappingStopped("Mapping stopped by the operator.")])
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                             (), (), lambda _: None, prompt).run()
        self.assertEqual(prompt.call_count, 2)
        self.assertIn("check 2 of 3", prompt.call_args.args[0])
        self.assertTrue(prompt.call_args.args[2])
        self.assertEqual(driver.clicked, ["Settings"])
        self.assertEqual(len(graph["screens"]), 1)
        self.assertIn("operator", graph["stopReason"])
        self.assertEqual(graph["coverageStatus"], "PARTIAL")

    def test_keep_open_stops_at_unverified_return_without_tapping_another_path(self):
        class NoReturn(AndroidApp):
            @property
            def page_source(self):
                xml = super().page_source
                return xml.replace('clickable="true"', 'clickable="false"') if self.screen == "settings" else xml

        driver = NoReturn()
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                             (), (), lambda _: None, None).run()
        self.assertEqual(driver.clicked, ["Settings"])
        self.assertIn("previous screen", graph["stopReason"])
        self.assertEqual({entry["title"] for entry in graph["screens"]}, {"Home", "Settings"})

    def test_keep_open_resumes_siblings_after_a_tab_returns_to_parent(self):
        class Tabs(AndroidApp):
            @property
            def page_source(self):
                if self.screen == "settings":
                    return super().page_source.replace('text="Back"', 'text="Home"').replace(':id/back', ':id/home')
                return super().page_source

            def find_elements(self, strategy, value):
                elements = super().find_elements(strategy, value)
                if self.screen == "settings":
                    for element in elements:
                        element.click = self.go_home
                return elements

            def go_home(self):
                self.clicked.append("Home")
                self.screen = "home"

        driver = Tabs()
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                             (), (), lambda _: None, None).run()
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(driver.clicked, ["Settings", "Home", "Help", "Back"])

    def test_scroll_reveals_new_content_before_help_or_back_with_limited_paths(self):
        class LongSettings(AndroidApp):
            @property
            def page_source(self):
                root = ET.fromstring(super().page_source)
                if self.screen == "settings":
                    root[0].set("scrollable", "true")
                return ET.tostring(root, encoding="unicode")

            def swipe(self, *_):
                self.clicked.append("Scroll")
                self.screen = "help"

        driver = LongSettings()
        graph = self.map(driver, maxTotalPaths=3)
        self.assertEqual(driver.clicked, ["Settings", "Settings", "Scroll"])
        self.assertEqual(len(graph["screens"]), 3)
        self.assertEqual(graph["screens"][2]["path"][-1]["screen"], "screen_0002")
        self.assertEqual(graph["coverageStatus"], "PARTIAL")

    def test_keep_open_recovers_menu_after_nested_home_and_records_the_return(self):
        class Menus(AndroidApp):
            @property
            def page_source(self):
                root = ET.Element("hierarchy")
                menus = {"home": ["Settings"], "settings": ["Appearance", "About", "Back"],
                         "appearance": ["Home"], "about": ["Back"]}
                for label in menus[self.screen]:
                    ET.SubElement(root, "node", {
                        "class": "android.widget.Button", "package": self.app_id, "clickable": "true",
                        "resource-id": self.app_id + ":id/" + label, "text": label, "bounds": "[0,10][90,50]"})
                return ET.tostring(root, encoding="unicode")

            def find_elements(self, strategy, value):
                elements = super().find_elements(strategy, value)
                for element in elements:
                    element.click = lambda label=element.attrs["text"]: self.navigate(label)
                return elements

            def navigate(self, label):
                self.clicked.append(label)
                if label == "Back":
                    self.screen = "settings" if self.screen == "about" else "home"
                else:
                    self.screen = label.lower()

        driver = Menus()
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                             (), (), lambda _: None, None).run()
        self.assertIsNone(graph["stopReason"])
        self.assertEqual(driver.clicked, ["Settings", "Appearance", "Home", "Settings", "About", "Back", "Back"])
        self.assertEqual([step["label"] for step in graph["transitions"]], driver.clicked)
        self.assertEqual(graph["transitions"][-1]["to"], "screen_0001")

    def test_external_route_is_scoped_to_app_and_path_in_both_mapping_modes(self):
        driver = AndroidApp()
        policy = {"screenMapExternalRoutes": {driver.app_id: [["Settings", "Back"]]}}
        for graph in (self.map(driver, **policy), live_screen_map.OpenScreenMap(
                AndroidApp(), "android", driver.app_id, self.root, {**self.cfg, **policy},
                (), (), lambda _: None, None).run()):
            control = graph["screens"][1]["controls"][0]
            self.assertEqual(control["status"], "blocked")
            self.assertIn("external app", control["reason"])
        other = self.map(AndroidApp("other.app"), **policy)
        self.assertEqual(other["screens"][1]["controls"][0]["status"], "mapped")

    def test_settings_rows_are_eligible_but_choices_and_dangerous_children_are_blocked(self):
        class Options(AndroidApp):
            @property
            def page_source(self):
                root = ET.Element("hierarchy")
                for label in ("Region settings", "Light mode / Dark mode", "Dark mode", "Theme settings"):
                    row = ET.SubElement(root, "node", {
                        "package": self.app_id, "class": "android.view.ViewGroup", "clickable": "true",
                        "bounds": "[0,20][100,50]",
                    })
                    child = ET.SubElement(row, "node", {"class": "android.widget.TextView", "text": label})
                    if label == "Theme settings":
                        child.set("resource-id", self.app_id + ":id/delete")
                return ET.tostring(root, encoding="unicode")

        driver = Options()
        state = screen_map.snapshot(driver, "android", driver.app_id, self.cfg, ())
        self.assertEqual([c["status"] for c in state.controls], ["unexplored", "unexplored", "blocked", "blocked"])

    def test_nested_rows_are_distinguished_and_replayed_by_visible_child(self):
        class NestedRows(AndroidApp):
            @property
            def page_source(self):
                if self.screen != "home":
                    return super().page_source
                root = ET.Element("hierarchy")
                for label in ("Help", "Settings", "Print", "About", "About"):
                    row = ET.SubElement(root, "node", {
                        "package": self.app_id, "class": "android.view.ViewGroup", "clickable": "true",
                        "enabled": "true", "bounds": "[0,20][100,50]",
                    })
                    ET.SubElement(row, "node", {"class": "android.widget.TextView", "text": label})
                return ET.tostring(root, encoding="unicode")

            def find_elements(self, strategy, value):
                if strategy != "xpath":
                    return super().find_elements(strategy, value)
                matches = []
                for row in ET.fromstring(self.page_source):
                    label = row[0].get("text")
                    if value == f'//*[@text="{label}"]/ancestor::*[@clickable="true"][1]':
                        element = FixtureElement(self, row.attrib)
                        element.click = lambda text=label: self.navigate(text)
                        matches.append(element)
                return matches

            def navigate(self, text):
                self.clicked.append(text)
                self.screen = text.lower()

        driver = NestedRows()
        graph = self.map(driver, maxTotalPaths=3)
        self.assertEqual(driver.clicked, ["Settings", "Help"])
        controls = graph["screens"][0]["controls"]
        self.assertEqual([item["status"] for item in controls], ["mapped", "mapped", "blocked", "blocked", "blocked"])
        scenario = screen_map.draft_scenario("nested", graph)
        scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
        result = runner.run_scenario("unused", {"udid": "fixture", "screenMapPolicy": self.cfg}, "android",
                                     scenario, self.root, session=driver, installed_app_id=driver.app_id)
        self.assertEqual(result["status"], "passed")

    def test_keep_open_recaptures_a_late_loading_destination_without_tapping_again(self):
        class LateContent(AndroidApp):
            settled = False

            @property
            def page_source(self):
                xml = super().page_source
                if self.screen == "settings" and not self.settled:
                    return xml.replace('text="Settings"', 'text="Loading"')
                return xml

            def save_screenshot(self, path):
                if self.screen == "settings":
                    self.settled = True
                return super().save_screenshot(path)

        driver = LateContent()
        graph = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, self.cfg,
                                             (), (), lambda _: None, None).run()
        self.assertEqual({screen["title"] for screen in graph["screens"]}, {"Home", "Settings", "Help"})
        self.assertEqual(driver.clicked, ["Settings", "Back", "Help", "Back"])
        self.assertIsNone(graph["stopReason"])

    def test_keep_open_ios_only_scopes_wda_to_a_foreground_app(self):
        driver = Mock()
        driver.query_app_state.side_effect = [4, 3]
        driver.execute_script.return_value = {"bundleId": "com.apple.springboard"}
        with patch.object(type(driver.switch_to), "alert", new_callable=PropertyMock, create=True,
                          side_effect=NoAlertPresentException()):
            mapper = live_screen_map.OpenScreenMap(driver, "ios", "example.ios", self.root, self.cfg,
                                                  (), (), lambda _: None, None)
            mapper._verify_foreground()
        driver.update_settings.assert_called_once_with({"defaultActiveApplication": "example.ios"})
        with self.assertRaisesRegex(screen_map.MappingBlocked, "foreground"):
            mapper._verify_foreground()

    def test_crawl_records_destinations_cycles_clickables_and_unverified_controls(self):
        driver = AndroidApp()
        graph = self.map(driver)
        screens = {screen["title"]: screen for screen in graph["screens"]}
        self.assertEqual(set(screens), {"Home", "Settings", "Help"})
        home = {control["label"]: control for control in screens["Home"]["controls"]}
        self.assertEqual(home["Settings"]["destination"], screens["Settings"]["id"])
        self.assertEqual(home["Print"]["status"], "blocked")
        self.assertEqual(home["?"]["status"], "blocked")
        self.assertNotIn("Print", driver.clicked)
        self.assertEqual(screens["Settings"]["controls"][0]["destination"], screens["Home"]["id"])
        self.assertEqual(graph["coverageStatus"], "PARTIAL")
        self.assertEqual(graph["resetIsolationStatus"], "NON_DETERMINISTIC")
        self.assertTrue((self.root / screens["Home"]["capture"]).is_file())
        scenario = screen_map.draft_scenario("test", graph)
        self.assertEqual(sum(step["type"] == "checkpoint" for step in scenario["steps"]), 5)
        with self.assertRaisesRegex(ValueError, "approval"):
            runner.run_scenario("unused", {}, "android", scenario, self.root)

    def test_waits_past_a_splash_on_each_relaunch_during_mapping_and_replay(self):
        with patch.object(screen_map.time, "sleep"):
            driver = SlowLaunchApp()
            graph = self.map(driver)
            self.assertIsNone(graph["error"])
            self.assertEqual({screen["title"] for screen in graph["screens"]}, {"Home", "Settings", "Help"})
            self.assertIn("Settings", driver.clicked)
            scenario = screen_map.draft_scenario("test", graph)
            scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
            candidate = SlowLaunchApp("example.candidate")
            result = runner.run_scenario(
                "unused", {"udid": "fixture", "variantBaselineId": graph["appId"], "screenMapPolicy": self.cfg}, "android", scenario, self.root,
                session=candidate, installed_app_id=candidate.app_id,
            )
        self.assertEqual(result["status"], "passed")
        self.assertIn("Help", candidate.clicked)

    def test_splash_timeout_leaves_no_executable_scenario(self):
        graph = self.map(SlowLaunchApp(), screenMapLaunchTimeoutSeconds=0)
        self.assertIn("App stayed on the splash screen", graph["error"])
        self.assertFalse(graph["screens"])
        self.assertFalse(screen_map.draft_scenario("test", graph)["steps"])

    def test_locked_android_device_blocks_mapping_before_launch(self):
        driver = AndroidApp()
        with patch.object(driver, "is_locked", return_value=True), patch.object(driver, "terminate_app") as stop:
            graph = self.map(driver)
        self.assertIn("Unlock it", graph["error"])
        self.assertFalse(graph["screens"])
        stop.assert_not_called()

    def test_android_pager_maps_pages_in_both_directions_within_the_container(self):
        driver = PagerApp()
        activity = []
        graph = screen_map.crawl(driver, "android", driver.app_id, self.root, self.cfg, progress=activity.append)
        screens = {screen["title"]: screen for screen in graph["screens"]}
        self.assertEqual(set(screens), {"Guide 1", "Guide 2", "Guide 3"})
        self.assertIn("Checking path 1 · Launch", activity)
        self.assertTrue(any(entry.startswith("Checking path 2 · Launch → Swipe left") for entry in activity))
        second = {control["kind"]: control for control in screens["Guide 2"]["controls"]}
        self.assertEqual(second["swipe_left"]["destination"], screens["Guide 3"]["id"])
        self.assertEqual(second["swipe_right"]["destination"], screens["Guide 1"]["id"])
        for start_x, start_y, end_x, end_y in driver.clicked:
            self.assertEqual(start_y, end_y)
            self.assertTrue(10 < start_x < 90 and 10 < end_x < 90 and 35 < start_y < 95)

        scenario = screen_map.draft_scenario("pager", graph)
        scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
        result = runner.run_scenario(
            "unused", {"udid": "fixture", "screenMapPolicy": self.cfg}, "android", scenario,
            self.root, session=driver, installed_app_id=driver.app_id,
        )
        self.assertEqual(result["status"], "passed")

    def test_returning_to_a_known_pager_page_does_not_repeat_swipes_with_changed_footer(self):
        class ChangingFooterPager(PagerApp):
            def activate_app(self, app_id):
                super().activate_app(app_id)
                self.reached_end = False

            @property
            def page_source(self):
                doc = ET.fromstring(super().page_source)
                if self.reached_end and self.screen == "home":
                    ET.SubElement(doc, "node", {
                        "package": self.app_id, "class": "android.widget.Button", "text": "Settings",
                        "resource-id": self.app_id + ":id/settings", "clickable": "true", "bounds": "[0,95][100,100]",
                    })
                return ET.tostring(doc, encoding="unicode")

            def swipe(self, *args):
                super().swipe(*args)
                self.reached_end |= self.page == 3

        graph = self.map(ChangingFooterPager())
        pages = [screen for screen in graph["screens"] if "Guide" in screen["title"]]
        self.assertEqual(sorted(screen["title"] for screen in pages), ["Guide 1", "Guide 2", "Guide 2", "Guide 3"])
        returned, = [screen for screen in pages if screen["title"] == "Guide 2" and len(screen["path"]) == 3]
        for control in returned["controls"]:
            if control["kind"].startswith("swipe_"):
                self.assertEqual(control["status"], "unexplored")
                self.assertIn("already tested", control["reason"])
                self.assertNotIn("destination", control)
        settings, = [control for control in returned["controls"] if control["label"] == "Settings"]
        self.assertEqual(settings["status"], "mapped")
        self.assertEqual(graph["coverageStatus"], "PARTIAL")

    def test_configured_native_pager_button_takes_priority_and_replaces_only_a_successful_swipe(self):
        class ArrowPager(PagerApp):
            def __init__(self, *, move_on_tap):
                super().__init__()
                self.move_on_tap = move_on_tap

            @property
            def page_source(self):
                doc = ET.fromstring(super().page_source)
                ET.SubElement(doc, "node", {
                    "package": self.app_id, "class": "android.widget.ImageView", "content-desc": "Fixture logo",
                    "resource-id": self.app_id + ":id/next", "clickable": "true", "bounds": "[90,35][100,95]",
                })
                return ET.tostring(doc, encoding="unicode")

            def find_elements(self, strategy, value):
                elements = super().find_elements(strategy, value)

                def next_page():
                    self.clicked.append("Next")
                    if self.move_on_tap:
                        self.page = min(self.page + 1, 3)

                for element in elements:
                    if element.attrs.get("resource-id") == self.app_id + ":id/next":
                        element.click = next_page
                return elements

        pager = "${APP_ID}:id/helpPager"
        button = "${APP_ID}:id/next"
        for move_on_tap in (True, False):
            with self.subTest(move_on_tap=move_on_tap):
                driver = ArrowPager(move_on_tap=move_on_tap)
                graph = self.map(driver, maxDepth=1, screenMapNavigation={driver.app_id: [
                    {"strategy": "id", "value": button, "label": "Next page", "pager": pager},
                ]}, screenMapPagerButtons={driver.app_id: {pager: {"swipe_left": button}}})
                first = graph["screens"][0]
                by_kind = {control["kind"]: control for control in first["controls"]}
                self.assertEqual(driver.clicked[0], "Next")
                self.assertEqual(by_kind["tap"]["label"], "Next page")
                self.assertEqual(by_kind["tap"]["status"], "mapped" if move_on_tap else "unchanged")
                swipe = by_kind["swipe_left"]
                self.assertEqual(swipe["status"], "unexplored" if move_on_tap else "mapped")
                if move_on_tap:
                    self.assertIn("configured native button", swipe["reason"])
                    self.assertNotIn("destination", swipe)
                self.assertIn("Guide 2", [screen["title"] for screen in graph["screens"]])
                driver = ArrowPager(move_on_tap=move_on_tap)
                driver.activate_app(driver.app_id)
                config = {**self.cfg, "maxDepth": 1, "screenMapNavigation": {driver.app_id: [
                    {"strategy": "id", "value": button, "label": "Next page", "pager": pager},
                ]}, "screenMapPagerButtons": {driver.app_id: {pager: {"swipe_left": button}}}}
                observed = live_screen_map.OpenScreenMap(driver, "android", driver.app_id, self.root, config,
                                                        (), (), lambda _: None, None).run()
                swipe = next(c for c in observed["screens"][0]["controls"] if c["kind"] == "swipe_left")
                self.assertEqual(swipe["status"], "unexplored" if move_on_tap else "mapped")

    def test_old_approved_vertical_gesture_can_still_be_verified_on_a_pager(self):
        driver = PagerApp()
        driver.activate_app(driver.app_id)
        current = screen_map.snapshot(driver, "android", driver.app_id, self.cfg, [])
        review = {**current.controls[0], "kind": "scroll_down"}
        screen_map._move(driver, "android", driver.app_id, current, review, self.cfg)
        start_x, start_y, end_x, end_y = driver.clicked[-1]
        self.assertEqual(start_x, end_x)
        self.assertGreater(start_y, end_y)

    def test_bounded_map_leaves_frontier_containing_clickables(self):
        driver = AndroidApp()
        graph = self.map(driver, maxTotalPaths=1)
        self.assertEqual(len(graph["screens"]), 1)
        controls = graph["screens"][0]["controls"]
        self.assertEqual({item["label"] for item in controls if item["status"] == "unexplored"}, {"Settings", "Help"})
        self.assertFalse(driver.clicked)

    def test_app_specific_locator_does_not_override_deny_policy(self):
        driver = AndroidApp()
        locators = [{"strategy": "id", "value": "${APP_ID}:id/" + name} for name in ("navigation", "icon")]
        graph = self.map(driver, maxTotalPaths=1, screenMapNavigation={driver.app_id: locators})
        controls = {item["label"]: item for item in graph["screens"][0]["controls"]}
        self.assertEqual(controls["?"]["status"], "unexplored")
        self.assertEqual(controls["Print"]["status"], "blocked")

    def test_pager_scoped_navigation_does_not_authorize_the_same_button_elsewhere(self):
        driver = AndroidApp()
        policy = {driver.app_id: [{"strategy": "id", "value": "${APP_ID}:id/icon",
                                  "pager": "${APP_ID}:id/helpPager"}]}
        graph = self.map(driver, maxTotalPaths=1, screenMapNavigation=policy)
        button, = [control for control in graph["screens"][0]["controls"] if control["label"] == "?"]
        self.assertEqual(button["status"], "blocked")
        self.assertEqual(button["reason"], "Navigation intent could not be verified")

    def test_android_accessibility_control_with_no_resource_id_can_be_mapped(self):
        class NoResourceIds(AndroidApp):
            @property
            def page_source(self):
                doc = ET.fromstring(super().page_source)
                for node in doc.iter("node"):
                    if node.get("clickable") == "true":
                        node.attrib.pop("resource-id")
                        node.set("content-desc", node.get("text"))
                return ET.tostring(doc, encoding="unicode")

        driver = NoResourceIds()
        graph = self.map(driver)
        self.assertEqual({screen["title"] for screen in graph["screens"]}, {"Home", "Settings", "Help"})
        self.assertNotIn("Print", driver.clicked)

    def test_screen_change_during_capture_leaves_no_mapped_checkpoint(self):
        class ChangesDuringCapture(AndroidApp):
            def save_screenshot(self, path):
                self.screen = "help"
                return super().save_screenshot(path)

        graph = self.map(ChangesDuringCapture())
        self.assertFalse(graph["screens"])
        self.assertIn("changed", graph["error"])
        self.assertFalse(list(self.root.rglob("*.png")))

    def test_activity_transition_retries_the_read_without_repeating_the_tap(self):
        class ChangesDuringRead(AndroidApp):
            def activate_app(self, app_id):
                super().activate_app(app_id)
                self.current_activity = ".MainActivity"

            @property
            def page_source(self):
                source = super().page_source
                if self.screen == "settings":
                    self.current_activity = ".SettingsActivity"
                return source

        device = ChangesDuringRead()
        with patch.object(screen_map.time, "sleep"):
            graph = self.map(device, maxDepth=1)
            settings = next(s for s in graph["screens"] if s["title"] == "Settings")
            self.assertEqual(device.clicked.count("Settings"), 1)

            scenario = screen_map.draft_scenario("test", graph)
            scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
            candidate = ChangesDuringRead()
            runtime = {"udid": "fixture", "screenMapPolicy": self.cfg}
            result = runner.run_scenario("unused", runtime, "android", scenario, self.root,
                                         session=candidate, installed_app_id=candidate.app_id)
            self.assertIn(settings["id"], result["checkpointsCaptured"])
            self.assertEqual(candidate.clicked.count("Settings"), 1)

    def test_destination_capture_discards_the_old_frame_without_repeating_the_tap(self):
        class ChangesDuringDestinationCapture(AndroidApp):
            def save_screenshot(self, path):
                color = (0, 255, 0)
                if self.screen == "settings":
                    color = (255, 0, 0)
                    self.screen = "help"
                Image.new("RGB", (100, 100), color).save(path)
                return True

        device = ChangesDuringDestinationCapture()
        graph = self.map(device, maxDepth=1)
        home, help_screen = graph["screens"]
        self.assertEqual(help_screen["title"], "Help")
        routes = {control["label"]: control for control in home["controls"]}
        self.assertEqual(routes["Settings"]["destination"], help_screen["id"])
        self.assertEqual(routes["Help"]["destination"], help_screen["id"])
        self.assertEqual(device.clicked.count("Settings"), 1)
        with Image.open(self.root / help_screen["capture"]) as screenshot:
            self.assertEqual(screenshot.getpixel((50, 50)), (0, 255, 0))

    def test_replay_binds_android_locator_to_variant_and_checks_destination(self):
        scenario = screen_map.draft_scenario("test", self.map(AndroidApp()))
        scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
        runtime = {"udid": "fixture", "screenMapPolicy": self.cfg, "checkpointSettleSeconds": 0}
        runtime["variantBaselineId"] = scenario["screenMap"]["appId"]
        candidate = AndroidApp("example.candidate", mismatched_destination=True)
        results = runner.run_scenario("unused", runtime, "android", scenario, self.root, session=candidate,
                                      installed_app_id=candidate.app_id)
        self.assertEqual(results["status"], "failed")
        self.assertIn("Settings", candidate.clicked)
        self.assertIn("Help", candidate.clicked)
        settings = next(s for s in scenario["screenMap"]["screens"] if s["title"] == "Settings")
        help_screen = next(s for s in scenario["screenMap"]["screens"] if s["title"] == "Help")
        self.assertIn(settings["id"], results["mappedPathFailures"])
        self.assertIn(help_screen["id"], results["checkpointsCaptured"])
        self.assertEqual(screen_map.write_coverage(self.root, [scenario], [])["android"]["coverageStatus"], "PARTIAL")
        scenario["steps"][0]["type"] = "tap"
        with self.assertRaisesRegex(ValueError, "approval"):
            screen_map.validate_review(scenario)

    def test_replay_allows_reviewed_app_dialog_and_stops_at_permission_surface(self):
        mapping = {"appId": "example.app", "screens": [
            {"id": "choice", "match": {"fingerprint": "fixture", "markers": []}},
        ]}
        mapping.update(platform="android", version=1)
        mapping["screens"][0].update(controls=[], path=[])
        scenario = screen_map.draft_scenario("test", mapping)
        scenario["review"] = {"status": "approved", "digest": screen_map.scenario_digest(scenario)}
        playback = screen_map.Playback(Mock(), "android", {"udid": "fixture"}, None, scenario)
        observed = screen_map.Snapshot("fixture", {}, (), [], False, {}, {}, "Choose a test option.", "region")
        with patch.object(screen_map, "snapshot", return_value=observed):
            self.assertIs(playback.require_screen("choice"), observed)
            observed.user_gate = "permission"
            with self.assertRaises(screen_map.MappingBlocked):
                playback.require_screen("choice")

    def test_permission_window_blocks_controls_and_live_external_app_stops_replay(self):
        class WithOverlay(AndroidApp):
            @property
            def page_source(self):
                doc = ET.fromstring(super().page_source)
                ET.SubElement(doc, "node", {"package": "com.android.permissioncontroller", "text": "Allow"})
                return ET.tostring(doc, encoding="unicode")

        driver = WithOverlay()
        graph = self.map(driver)
        self.assertFalse(driver.clicked)
        self.assertTrue(all(control["status"] == "blocked" for control in graph["screens"][0]["controls"]))
        driver.current_package = "example.external"
        with self.assertRaisesRegex(screen_map.MappingBlocked, "foreground"):
            screen_map.snapshot(driver, "android", driver.app_id, self.cfg, [])

    def test_interactive_mapping_retries_a_permission_route_only_once(self):
        class NeedsPermission(AndroidApp):
            granted = False

            @property
            def page_source(self):
                doc = ET.fromstring(super().page_source)
                if self.screen == "settings" and not self.granted:
                    ET.SubElement(doc, "node", {"package": "com.android.permissioncontroller", "text": "Allow"})
                return ET.tostring(doc, encoding="unicode")

        for decision, grant in ((True, True), (True, False), (False, False)):
            with self.subTest(decision=decision, grant=grant):
                driver = NeedsPermission()
                prompts = []

                def respond(message, route, can_skip):
                    prompts.append((message, route, can_skip))
                    driver.granted = grant
                    return decision

                graph = screen_map.crawl(driver, "android", driver.app_id, self.root, self.cfg,
                                         progress=lambda _: None, request_input=respond)
                settings = next(c for c in graph["screens"][0]["controls"] if c["label"] == "Settings")
                self.assertEqual(settings["status"], "mapped" if grant else "blocked")
                self.assertEqual(len(prompts), 1)
                self.assertIn("permission prompt", prompts[0][0])
                self.assertIn("Settings", prompts[0][1])
                self.assertTrue(prompts[0][2])
                self.assertNotIn("Allow", driver.clicked)
                if not grant:
                    self.assertIn("still required" if decision else "User skipped", settings["reason"])
                self.assertEqual(graph["coverageStatus"], "PARTIAL")

    def test_region_then_privacy_prompt_before_replaying_launch(self):
        class OnboardingApp(AndroidApp):
            gate = "region"

            @property
            def page_source(self):
                if self.gate == "home":
                    return super().page_source
                doc = ET.Element("hierarchy")
                title, choice, button = (("Set location", "Europe", "Next") if self.gate == "region"
                                         else ("Privacy Policy", "I agree to the privacy policy", "OK"))
                for role, label, extra in (
                    ("TextView", title, {}),
                    ("RadioButton", choice, {"checkable": "true", "clickable": "true"}),
                    ("Button", button, {"clickable": "true", "enabled": "false"}),
                ):
                    ET.SubElement(doc, "node", {"package": self.app_id, "class": "android.widget." + role,
                                               "text": label, "bounds": "[0,0][100,40]", **extra})
                return ET.tostring(doc, encoding="unicode")

        driver = OnboardingApp()
        observed = screen_map.snapshot(driver, "android", driver.app_id, self.cfg, [])
        self.assertEqual([(c["label"], c["status"]) for c in observed.controls if c["kind"] == "radio"],
                         [("Europe", "blocked")])
        prompts = []

        def respond(message, route, can_skip):
            prompts.append(message)
            self.assertEqual(route, "Launch")
            self.assertFalse(can_skip)
            self.assertFalse(driver.clicked)
            driver.gate = "privacy" if driver.gate == "region" else "home"
            return True

        graph = screen_map.crawl(driver, "android", driver.app_id, self.root, self.cfg,
                                 progress=lambda _: None, request_input=respond)
        self.assertIsNone(graph["error"])
        self.assertEqual(len(prompts), 2)
        self.assertIn("test region", prompts[0])
        self.assertIn("privacy", prompts[1])
        self.assertEqual(graph["screens"][0]["title"], "Home")

    def test_read_only_privacy_page_does_not_require_consent(self):
        class PrivacyDocument(AndroidApp):
            @property
            def page_source(self):
                return (f'<hierarchy><node package="{self.app_id}" class="android.widget.TextView" '
                        'text="Privacy Policy"/>'
                        f'<node package="{self.app_id}" class="android.widget.Button" '
                        'clickable="true" text="Close" bounds="[0,10][100,50]"/></hierarchy>')

        driver = PrivacyDocument()
        snapshot = screen_map.snapshot(driver, "android", driver.app_id, self.cfg, [])
        self.assertIsNone(snapshot.user_action)
        self.assertEqual(snapshot.controls[0]["status"], "unexplored")

    def test_named_ios_screen_identity_ignores_process_id(self):
        class IOSApp:
            pid = 50
            page_source = ('<AppiumAUT><XCUIElementTypeApplication type="XCUIElementTypeApplication">'
                           '<XCUIElementTypeButton type="XCUIElementTypeButton" name="info" label="About" '
                           'enabled="true" visible="true" x="1" y="2" width="35" height="41"/>'
                           '</XCUIElementTypeApplication></AppiumAUT>')

            def execute_script(self, _command, _args):
                self.pid += 1
                return {"bundleId": "example.ios", "pid": self.pid}

        driver = IOSApp()
        first = screen_map.snapshot(driver, "ios", "example.ios", self.cfg, [])
        second = screen_map.snapshot(driver, "ios", "example.ios", self.cfg, [])
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(first.controls[0]["status"], "unexplored")


if __name__ == "__main__":
    unittest.main()
