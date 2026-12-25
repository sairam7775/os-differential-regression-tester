"""Package the committed UI Review runtime. Run python3 scripts/package_release.py [output.zip]."""

import argparse
from io import BytesIO
import json
from pathlib import Path
import subprocess
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST: tuple[str, ...] = (
    "VERSION",
    "requirements.txt",
    "osdiff.py",
    *(f"osdiff/{m}.py" for m in (
        "__init__", "app_catalog", "compare", "crawler", "dashboard", "design",
        "devices", "difference_types", "evidence", "file_picker", "fsutil",
        "installed", "layout_review", "live_screen_map", "mapped_workbook", "market", "mini_link",
        "pdf_report", "readiness", "report_inputs", "report_metadata",
        "runner", "scenario_file", "screen_map", "system_ui", "viewport",
    )),
    "dashboard.html",
    "dashboard/dashboard.css",
    "dashboard/dashboard.js",
    "dashboard/icons.svg",
    "dashboard/mark.svg",
    "scripts/osdiff.sh",
    "scripts/osdiff.ps1",
    "scripts/setup-local.sh",
    "scripts/setup-local.ps1",
    "config/local-config.json",
    "config/tool-versions.json",
    "scenarios/core_navigation.json",
    "scenarios/examples/launch_screen.json",
    "scenarios/examples/mini_link_settings.xlsx",
    "docs/UI-Review-Guide.pdf",
    "docs/templates/ui_review_scenario.xlsx",
    "docs/examples/figma-manifest.json",
    "apps/.gitkeep",
    "runs/.gitkeep",
)

START_HERE = """UI Review {version} release candidate
Source commit {commit}

Extract the ZIP into a writable folder. Open docs/UI-Review-Guide.pdf for
setup, test procedures, limitations and the feature tree. Run commands from
the extracted folder.
Setup downloads dependencies and needs Python 3.10+, Node.js 22.12+ (22.x)
or 24+, and npm 10+. Use Android SDK platform tools and a JDK for Android.
iOS requires macOS, Xcode and WebDriverAgent signing for a physical phone.

macOS or Linux
  bash scripts/setup-local.sh
  bash scripts/osdiff.sh doctor --mode market
  bash scripts/osdiff.sh dashboard --open

Windows PowerShell (Android)
  .\\scripts\\setup-local.ps1
  .\\scripts\\osdiff.ps1 doctor --mode market --platform android
  .\\scripts\\osdiff.ps1 dashboard --open

Choose a test type and select the connected devices and apps. Run Check
setup only when available. Use test accounts and review app permissions.
Reports, screen captures, logs and original inputs can contain private
information. Review them before sharing. Keep the runs folder private.
"""


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path)
    args = parser.parse_args()
    commit = git("rev-parse", "HEAD").decode().strip()
    version = git("show", f"{commit}:VERSION").decode().strip()
    manifest = json.loads(git("show", f"{commit}:TOOL_MANIFEST.json"))
    if version != manifest["version"] or not version.replace(".", "").isdigit():
        parser.error("Check VERSION and TOOL_MANIFEST.json before packaging.")
    name = f"UI-Review-{version}-rc-{commit[:8]}"
    output = args.output or ROOT / "dist" / f"{name}.zip"
    data = BytesIO(git("archive", "--format=zip", f"--prefix={name}/", commit, "--", *ALLOWLIST))
    with ZipFile(data, "a") as archive:
        paths = {entry.filename for entry in archive.infolist() if not entry.is_dir()}
        if paths != {f"{name}/{path}" for path in ALLOWLIST} or archive.testzip():
            parser.error("Archive content differs from the release file list.")
        guide = ZipInfo(f"{name}/START_HERE.txt", archive.infolist()[0].date_time)
        guide.external_attr = 0o100644 << 16
        archive.writestr(guide, START_HERE.format(version=version, commit=commit))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(data.getbuffer())
    print(output.resolve())


if __name__ == "__main__":
    main()
