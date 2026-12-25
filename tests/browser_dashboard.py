"""Optional Chrome smoke test of the loopback dashboard. No phone or Appium needed."""

from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from PIL import Image

from osdiff import dashboard

CHECKS = """
const el = id => document.getElementById(id);
const waitUntil = predicate => new Promise(resolve => {
  const timer = setInterval(() => {
    if (predicate()) { clearInterval(timer); resolve(); }
  }, 50);
});
(async () => {
  await waitUntil(() => el('form-hint').textContent.includes('Test inventory warning'));
  await waitUntil(() => el('activity-status').dataset.status === 'BLOCKED');
  if (el('error-dialog').open) return;
  if (el('workspace').hidden || !el('attach-original-inputs').checked) return;
  if (!document.querySelector('.mode svg').getBBox().width) return;
  el('attach-original-inputs').click();
  document.querySelector('input[value="compare-design"]').click();
  if (el('attach-original-inputs').checked || el('start').disabled !== true) return;
  if (!el('form-hint').textContent.includes('Test inventory warning')) return;
  document.querySelector('input[value="market-run"]').click();
  document.querySelector('.primary[data-go-step="2"]').click();
  el('field-baselineDevice').value = 'fixture';
  el('field-candidateDevice').value = 'fixture';
  el('field-candidateDevice').dispatchEvent(new Event('input', { bubbles: true }));
  const phoneError = el('target-error');
  if (phoneError.hidden || !phoneError.textContent.includes('same phone') ||
      !el('field-candidateDevice').parentElement.contains(phoneError) ||
      getComputedStyle(phoneError).color !== 'rgb(161, 25, 34)') return;
  el('field-candidateDevice').dispatchEvent(new Event('change', { bubbles: true }));
  if (!el('error-dialog').open || el('error-message').textContent !== phoneError.textContent) return;
  el('error-dialog').close();
  await waitUntil(() => document.activeElement === el('field-candidateDevice'));
  el('choose-scenario').click();
  if (!el('error-dialog').open || el('error-message').textContent !== phoneError.textContent) return;
  // A second failure while the dialog is open replaces the first message.
  el('field-candidateDevice').value = 'fixture-2';
  el('choose-scenario').click();
  if (!el('error-message').textContent.includes('store app')) return;
  el('error-dialog').close();
  el('field-candidateDevice').dispatchEvent(new Event('input', { bubbles: true }));
  if (phoneError.textContent.includes('same phone') || el('field-candidateDevice').hasAttribute('aria-invalid')) return;
  document.querySelector('.wizard-progress [data-go-step="1"]').click();
  document.querySelector('input[value="compare-installed"]').click();
  document.querySelector('.primary[data-go-step="2"]').click();
  el('field-device').value = 'fixture';
  el('field-baselineAppId').value = 'app.first';
  el('field-candidateAppId').value = 'app.second';
  el('choose-scenario').click();
  document.querySelector('input[value="launch"]').click();
  el('review-run').click();
  if (!el('run-selection').textContent.includes('Launch screen only')) return;
  document.querySelector('.wizard-progress [data-go-step="1"]').click();
  document.querySelector('input[value="compare-design"]').click();
  document.querySelector('.primary[data-go-step="2"]').click();
  el('field-device').value = 'fixture';
  el('field-baselineAppId').value = 'app.first';
  el('choose-scenario').click();
  el('review-run').click();
  if (!el('error-dialog').open || !el('error-message').textContent.includes('JSON or Excel procedure')) return;
  el('error-dialog').close();
  el('browse-folder').click();
  await waitUntil(() => el('folder-dialog').open);
  if (el('folder-png-option').hidden || el('folder-png').checked) return;
  if (!el('folder-apply').disabled || el('folder-files').querySelector('input:checked')) return;
  el('folder-files').querySelector('input[value="flow.json"]').click();
  el('folder-png').click();
  el('folder-apply').click();
  await waitUntil(() => el('input-preview').dataset.state === 'ok');
  if (!el('selected-files').textContent.includes('home → home.png') || el('review-run').disabled) return;
  if (document.documentElement.scrollWidth > window.innerWidth) return;
  if (el('design-bars').value !== 'auto') return;
  el('design-layout-review').click();
  if (!el('design-viewport-field').hidden) return;
  el('design-layout-review').click();
  if (el('design-viewport-field').hidden) return;
  el('design-conditions').open = true;
  el('design-add-area').click();
  const area = el('design-areas');
  const coordinates = area.querySelectorAll('input[type="number"]');
  if (coordinates.length !== 4 || coordinates[0].value !== '0') return;
  coordinates[2].value = '8';
  coordinates[3].value = '12';
  coordinates[3].dispatchEvent(new Event('input', { bubbles: true }));
  if (document.documentElement.scrollWidth > window.innerWidth) return;
  area.querySelector('button').click();
  if (area.children.length !== 0) return;
  // Exercise real loopback preview, preparation and storage with a simulated iPhone.
  el('platform').value = 'ios';
  el('platform').dispatchEvent(new Event('change'));
  el('field-device').value = 'test-ios';
  el('field-baselineAppId').value = 'app.first';
  el('design-navigation').value = 'manual';
  el('design-navigation').dispatchEvent(new Event('change'));
  el('manual-folder').value = 'exports';
  el('manual-folder').dispatchEvent(new Event('input', { bubbles: true }));
  const bar = el('design-progress-bar');
  const ready = () => !el('manual-capture').disabled;
  const saved = () => !el('manual-load').disabled && !ready();
  await waitUntil(() => !el('figma-preview').hidden && el('figma-preview').naturalWidth);
  if (bar.value !== 0 || bar.max !== 2 || ready() || el('figma-filename').textContent !== 'Home.png') return;
  el('manual-load').click();
  await waitUntil(ready);
  el('manual-name').value = 'First capture';
  el('manual-capture').click();
  await waitUntil(saved);
  if (bar.value !== 0 || el('figma-state').textContent !== 'To capture' ||
      !el('form-error').textContent.includes('lost the foreground') ||
      !el('error-dialog').open || !el('error-message').textContent.includes('lost the foreground')) return;
  el('error-dialog').close();
  el('manual-prepare').click();
  await waitUntil(ready);
  if (el('manual-name').value !== 'First capture' || el('figma-filename').textContent !== 'Home.png') return;
  el('manual-capture').click();
  await waitUntil(saved);
  if (bar.value !== 1 || el('manual-next').hidden) return;
  el('manual-list').querySelector('.manual-actions button').click();
  await waitUntil(ready);
  el('manual-capture').click();
  await waitUntil(saved);
  if (bar.value !== 1 || bar.max !== 2 || el('manual-reference').options.length !== 2) return;
  el('manual-next').click();
  await waitUntil(ready);
  if (el('figma-filename').textContent !== 'Settings.png' || el('figma-preview').hidden) return;
  el('manual-capture').click();
  await waitUntil(saved);
  if (bar.value !== 2 || !el('manual-next').hidden) return;
  el('manual-list').querySelector('.manual-actions button:last-child').click();
  if (bar.value !== 1 || el('manual-next').hidden || document.documentElement.scrollWidth > innerWidth) return;
  const png = el('manual-list').querySelector('input');
  png.value = '';
  png.dispatchEvent(new Event('input', { bubbles: true }));
  el('manual-list').querySelector('.manual-actions button').click();
  await waitUntil(() => el('error-dialog').open);
  if (!el('error-message').textContent.includes('reference PNG') ||
      el('manual-capture').textContent !== 'Capture current screen') return;
  el('error-dialog').close();
  el('manual-prepare').click();
  await waitUntil(ready);
  if (el('manual-name').disabled || el('manual-list').children.length !== 1) return;
  el('manual-restore').click();
  await waitUntil(saved);
  document.body.dataset.smoke = 'passed';
})();
"""


def main():
    chrome = (os.getenv("CHROME_BIN") or shutil.which("chromium") or shutil.which("google-chrome")
              or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    inventory = {"android": {"supported": True, "devices": [{"id": "fixture", "name": "Test phone", "version": "15", "virtual": False},
                  {"id": "fixture-2", "name": "Other phone", "version": "16", "virtual": False}], "images": [],
                             "diagnostics": ["Test inventory warning"]},
                 "ios": {"supported": True, "devices": [{"id": "test-ios", "name": "Test phone", "version": "18"}]}}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "config.json").write_text("{}")
        (root / "flow.json").write_text(json.dumps({"name": "sample", "steps": [{"type": "checkpoint", "id": "home"}]}))
        Image.new("RGB", (50, 80)).save(root / "home.png")
        exports = root / "exports"
        exports.mkdir()
        # Identical bytes in distinct files must still count as two designs.
        for filename in ("Home.png", "Settings.png"):
            Image.new("RGB", (360, 720), "white").save(exports / filename)

        attempts = []

        def capture(_cfg, _platform, _device, _app, name):
            attempts.append(name)
            if len(attempts) == 1:
                raise ValueError("The baseline app lost the foreground.")
            return {"capture": str(exports / "Home.png"), "capturedAt": "test", "name": name, "size": [360, 720]}

        for asset in ("dashboard.html", "dashboard/dashboard.js", "dashboard/dashboard.css",
                      "dashboard/icons.svg", "dashboard/mark.svg"):
            (root / asset).parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / asset, root / asset)
        script = root / "dashboard/dashboard.js"
        # Simulate a reload in a tab which acknowledged this job on the previous page.
        script.write_text("sessionStorage.setItem('uiReview.lastFailedJob', 'previous');\n" +
                          script.read_text() + "\n" + CHECKS)
        with (ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler) as server,
              patch.object(dashboard, "inventory", return_value=inventory),
              patch.object(dashboard, "_ios_inventory", return_value=inventory["ios"]),
              patch.object(dashboard.file_picker, "choose_paths", return_value=["."])):
            server.dashboard = dashboard.Dashboard(root, "config.json", capture=capture)
            server.dashboard.job = dict(id="previous", status="BLOCKED", log=[], checks=[],
                                        mode="market-run", platform="android", phase="readiness")
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                result = subprocess.run([
                    chrome, "--headless=new", "--no-first-run", "--disable-background-networking",
                    "--disable-extensions", f"--user-data-dir={root / 'profile'}", "--virtual-time-budget=12000",
                    "--dump-dom", f"http://127.0.0.1:{server.server_port}/",
                ], capture_output=True, text=True, check=True, timeout=30)
                if 'data-smoke="passed"' not in result.stdout:
                    raise AssertionError("Dashboard failed diagnostic, attachment or Figma workflow checks")
            finally:
                server.shutdown()
                worker.join()
    print("Chrome dashboard checks passed")


if __name__ == "__main__":
    main()
