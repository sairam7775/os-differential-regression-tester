# OS Differential Regression Tester — v0.5.0

Use Appium to compare a mobile app across OS versions, compare two installed
app variants, or check an installed app against approved Figma PNGs. The tool
collects screenshots, native hierarchy, and action evidence and writes local
HTML and PDF reports. The physical OS comparison uses the same market-installed
app build on both phones.

## Current development status

The automated suite and fixture runs cover the dashboard, screen mapping,
and Figma workflows. A limited Mini Link+ top-screen check exercised the
physical Android capture and display override. Full physical market-run
release validation remains pending. [Validation scope](docs/DEVELOPER_GUIDE.md#testing-and-evidence) · [Baseline assessment](docs/BASELINE_ASSESSMENT.md)

## Choose a mode

![OSDiff Test type screen with installed-app, store-app, virtual OS, and Figma comparison choices](docs/images/dashboard-test-types.png)

| Command | Devices | App source | Execution |
| --- | --- | --- | --- |
| `market-run` | Two physical Android phones or iPhones | Already installed from the store; version/build equality is gated | Scripted scenarios or automatic discovery and replay |
| `auto-run` | Android emulators or iOS simulators | Operator-supplied APK or Simulator `.app` | Baseline discovery, candidate path replay |
| `run` | Android emulators or iOS simulators | Configured APK or Simulator `.app` | Explicit scenario steps/checkpoints |
| `compare-installed` | One Android or iOS device | Two apps already installed under distinct IDs | Same explicit scenarios for both apps |
| `compare-design` | One Android or iOS device | One installed app and approved Figma PNG exports | Compare mapped scenario screenshots against the selected design revision |

Virtual modes use the same configured binary path on both targets; they do not
independently inspect installed version/build metadata as market mode does.
Both virtual modes require a verified difference between the booted OS targets.
iOS execution requires macOS and Xcode. `doctor`, `list-targets`,
`list-real-devices`, and `open-report` are supporting commands.

For example, use `market-run` to compare the same store build across two
verified Android security patches. Use `compare-design` to check one installed
app's Settings screen against an approved PNG.

## Local dashboard

Start the dashboard from the repository root.

```bash
./scripts/osdiff.sh dashboard --open
```

Follow **Test type**, **Apps and devices**, **Scenario**, **Run**, and **Results**.
Choose **Android** or **iOS** and select the comparison that fits your inputs.
Select installed apps by name or enter their IDs. Use a reviewed map, a procedure
file, or an already-open screen where the workflow supports it. The dashboard
checks readiness and opens the results when the run finishes.
The server listens on `127.0.0.1:8765` by default.
Use `.\scripts\osdiff.ps1 dashboard --open` on Windows.
[Dashboard procedure](docs/USAGE_PROCEDURE.md#local-dashboard) · [Screen mapping and approval](docs/SCREEN_MAPPING.md)

Choose **One app against Figma designs** to compare scenario screenshots with
local design exports and save a highlighted image and PDF. Set the **Figma PNG**
column in Excel, use a JSON manifest, or pair a single PNG with a named route
or an open screen. Local Android procedures and named routes can match the
design viewport and restore the previous display settings after capturing. See the
[Figma comparison procedure](docs/USAGE_PROCEDURE.md#compare-an-installed-app-with-figma).

## Install and run locally

Start with [prerequisites](docs/PREREQUISITES.md) and
[test data preparation](docs/TEST_DATA_PREPARATION.md). The
[usage procedure](docs/USAGE_PROCEDURE.md) covers the dashboard, command
templates, and report review.

Prerequisites: Python 3.10+, Node `^20.19.0 || ^22.12.0 || >=24`, npm 10+,
Java/`JAVA_HOME` and Android platform-tools for Android, or macOS/Xcode/signing
for iOS. Appium/driver pins are in `config/tool-versions.json`; Python dependency
ranges are in `requirements.txt`.

On Windows, from the repository root:

```powershell
.\scripts\setup-local.ps1
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\scripts\osdiff.ps1 doctor --mode market --platform android
.\scripts\osdiff.ps1 list-real-devices
```

On macOS/Linux:

```bash
./scripts/setup-local.sh
./.venv/bin/python -m unittest discover -s tests -v
./scripts/osdiff.sh doctor --mode market --platform android
./scripts/osdiff.sh list-real-devices
```

Check dependency installation errors explicitly, particularly on Windows where
the baseline setup script does not check every Python command's exit code.
The CLI currently imports Pillow even for help/doctor; install Python dependencies
before using those commands. See [quick start](docs/QUICKSTART.md) for preparation.

## Compare two apps on one device

Install both variants under distinct package or bundle IDs, prepare equivalent
test state in each, and run a shared scenario against them:

```bash
./scripts/osdiff.sh compare-installed --platform android --device DEVICE_SERIAL \
  --baseline-app-id com.example.baseline --candidate-app-id com.example.candidate \
  --scenario scenarios/test-navigation.json --open
```

Create the scenario using your app's locators first. See the
[same-device procedure](docs/USAGE_PROCEDURE.md#compare-two-installed-apps-on-one-device)
for Android locator substitution, iOS usage, and report scope.

## Physical-device market comparison

Install the exact same market version/build on both dedicated devices, disable
automatic app updates, align comparable environment settings, and use test accounts.
After reviewing the [known safety defects](docs/BASELINE_ASSESSMENT.md), a configured
Android command has this form:

```bash
./scripts/osdiff.sh market-run \
  --platform android --app-id com.example.app \
  --baseline-device OLD_SERIAL --candidate-device NEW_SERIAL --open
```

For iOS on macOS:

```bash
./scripts/osdiff.sh market-run \
  --platform ios --app-id com.example.app \
  --baseline-device OLD_UDID --candidate-device NEW_UDID \
  --ios-app-store-confirmed --open
```

These are command templates, not evidence that the baseline is safe or validated.
All identifiers are placeholders. Market runtimes omit the Appium `app`
capability. Android normally clears only app data/permissions between paths;
it preserves the installed binary. iOS store origin requires operator attestation.
See [market-mode details](docs/REAL_DEVICE_MARKET_MODE.md).

## Reset, safety, and coverage

Android `android_clear_data` uses `pm clear`; real iOS `relaunch` does not reset
app data. A configured external iOS reset command is trusted when it exits zero,
and must preserve the store binary. Simulator reinstall is a virtual-mode operation.

Baseline discovery records blockers, failures, truncation, and exhausted limits.
`PARTIAL` automatic coverage makes the report `INVALID`. Complete coverage
requires baseline exploration, candidate replay of every retained path, usable
test inputs, and deterministic reset evidence on both targets.

Safe mode checks the live control's identity, visibility, enabled state, and deny
policy before clicking. An unverified target leaves the path incomplete.
Pairing, Bluetooth connections, printing/reprinting, firmware, purchases, and
destructive actions are excluded from automatic safe-mode operation. Review the
actions in explicit scenarios before running them.

## Results and artifacts

| Exit code | Meaning |
| --- | --- |
| `0` | Reported PASS/REVIEW with no reported High/Critical regression |
| `1` | Setup/configuration/tool exception |
| `2` | Reported candidate High/Critical regression |
| `3` | INVALID comparison or incomplete automatic coverage |
| `130` | Cancelled |

The intended compatibility sign-off also requires valid baseline evidence, exact
app version/build, verified OS difference, complete explored scope, valid artifacts,
and deterministic reset on both devices. Known baseline gaps mean exit zero alone
is not sufficient evidence. Overall report precedence is INVALID, FAIL, REVIEW, PASS.
In Figma mode, the verdict applies to the visual checkpoints against the supplied
references and tolerance. It does not establish OS compatibility.

```text
runs/<local-timestamp>-<token>[-mode]/
  android/ or ios/
    baseline/    # summaries, graph, scenario/checkpoint artifacts
    candidate/   # summaries, replay result, corresponding artifacts
  report/
    index.html   # side-by-side images and scored differences
    test-details.pdf # app and OS details, checkpoint results, and images
    comparison.json
    summary.json
    screen-captures/        # original baseline and candidate screenshots
    screen-comparisons/     # combined comparison and difference PNGs
    coverage.json          # automatic modes
    device-provenance.json # market mode
```

Artifacts are local. POSIX permissions are applied best-effort; Windows ACLs are
not configured. Screenshot masking is opt-in. Provenance masks/hashes primary
device IDs, but errors and traces need further sanitization; current XML redaction
can corrupt syntax. Use dedicated non-personal data and preserve artifact privacy.
Retention is disabled by default; positive `retentionDays` deletes old run folders.
The CLI uses an operating-system file lock to prevent concurrent runs from the
same checkout.

## Developer reading order

1. [Developer guide](docs/DEVELOPER_GUIDE.md): entry points, contracts, testing, and handoff.
2. [Architecture](docs/ARCHITECTURE.md): data flow and resource ownership.
3. [Configuration](docs/CONFIGURATION.md): every default field and CLI precedence.
4. [Artifacts](docs/ARTIFACTS.md): JSON/XML/image field meanings and result semantics.
5. [Baseline assessment](docs/BASELINE_ASSESSMENT.md): issues requiring fixes.
6. [Future reference](docs/FUTURE_REFERENCE.md): priorities and next-review checklist.

Agent instructions are in [AGENTS.md](AGENTS.md); Claude-specific orientation is in
[CLAUDE.md](CLAUDE.md). Follow [automatic discovery](docs/AUTO_DISCOVERY.md) and
[scenario format](docs/SCENARIOS.md) when extending existing behavior.

## Credits

sairam7775 created the OS Differential Regression Tester. OpenAI Codex assisted
with screen mapping, scenario review, and verification.
[Creator’s GitHub profile](https://github.com/sairam7775)
