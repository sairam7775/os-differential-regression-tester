# UI review usage procedure — v0.5.0

Choose the workflow for your question and prepare the starting state before
opening the dashboard. Use [prerequisites](PREREQUISITES.md) for host and
device setup and [test data preparation](TEST_DATA_PREPARATION.md) for account,
gallery, permission, theme, and design-reference inputs. Review the
[baseline assessment](BASELINE_ASSESSMENT.md) before relying on automatic
coverage or sharing artifacts.

## 1. Set up and check prerequisites

Run the commands from the repository root. Use Python 3.10+, Node
`^20.19.0 || ^22.12.0 || >=24`, and npm 10+. For virtual Android, install a JDK
and the Android SDK command-line tools, platform-tools, and emulator. If you
installed the SDK outside the Android Studio default location, set
`ANDROID_SDK_ROOT` or `ANDROID_HOME`. On macOS the CLI and dashboard look up an
installed JDK when `JAVA_HOME` is unset. On other hosts, configure `JAVA_HOME`.
For iOS, use macOS with Xcode and install the two Simulator runtimes you intend
to compare.

Check the interpreter selected by your shell before running setup. The shell
script uses `python3`, so adjust PATH if `python3 --version` shows an older
installation.

On macOS or Linux:

```bash
./scripts/setup-local.sh
./scripts/osdiff.sh doctor --mode virtual --platform android
./scripts/osdiff.sh list-targets
```

On Windows:

```powershell
.\scripts\setup-local.ps1
.\scripts\osdiff.ps1 doctor --mode virtual --platform android
.\scripts\osdiff.ps1 list-targets
```

Check the setup output for Python, npm, and Appium driver installation errors.
Resolve missing prerequisites identified by `doctor` before continuing. On
macOS, use `--platform ios` to check that Xcode works and the XCUITest driver is
installed. Use the dashboard's readiness check with the physical iOS target to
verify connectivity and WebDriverAgent signing. For subsequent Windows examples,
use `.\scripts\osdiff.ps1` and enter each command on one line.
[Quick start](QUICKSTART.md) · [Baseline assessment](BASELINE_ASSESSMENT.md)

## Compare two installed apps on one device

1. Install both variants on the selected phone or virtual device before running
   the tool. Each needs a distinct Android package ID or iOS bundle ID.
   When both variants use the same ID, create a test variant with a different
   ID so both can be installed simultaneously.
2. Prepare equivalent test accounts, permissions, and app state in both
   installs. The tool relaunches the target app for each scenario and preserves
   its data. Actions in your scenario can still change app or backend state.
   Keep the device unlocked and avoid interacting with it during the run.
3. Find the target's serial with `adb devices` on Android. For iOS, get the
   UDID from Xcode or `xcrun simctl list devices booted` for a booted Simulator.
   Physical iOS requires a working XCUITest/WebDriverAgent setup.
4. Prepare a shared scenario with at least one checkpoint. Use accessibility
   IDs that exist in both variants. An Android locator can also use
   `{"strategy": "id", "value": "${APP_ID}:id/home_title"}`, which substitutes
   each variant's package ID. Use `"${APP_ID}"` as the `appId` for explicit
   activate or terminate steps. Checkpoints must capture the target app in the
   foreground. [Scenario format](SCENARIOS.md)
5. Run the comparison and open the HTML report.

```bash
./scripts/osdiff.sh compare-installed --platform android --device DEVICE_SERIAL \
  --baseline-app-id com.fujifilm.instaxminiLink --candidate-app-id com.fujifilm.instaxminilinkforns \
  --scenario scenarios/test-navigation.json --open
```

For iOS, use `--platform ios --device DEVICE_UDID` and supply the bundle IDs.
The Android example pairs mini Link with its Nintendo Switch edition on one
phone. Complete each edition's onboarding before comparing. The editions may
expose different control IDs for the same destination. [Mini Link test evidence](MINI_LINK_VALIDATION.md)
Repeat `--scenario` for each journey to compare. The tool checks both installs
before executing the scenarios sequentially in one Appium session. It uses the
existing comparison thresholds, includes native text and values in hierarchy
matching, and ignores the two expected Android package prefixes on resource
IDs. Raw hierarchy artifacts retain the original IDs.

The report labels the baseline and candidate apps and records the shared OS
version when Appium provides it. Results cover the supplied journeys on that
device and its prepared state. For an SDK migration, record which SDK settings
each variant was built with from your build pipeline. The report includes
available SDK metadata. Use the build records to verify the intended SDK
settings for each installed variant.

## 2. Prepare a scripted comparison

1. Copy `config/local-config.json` to `config/test-local.json`. Keep this local
   file free of credentials and private device details.
2. For Android, set `android.appPath` to your test APK, `android.appPackage` and
   `android.appActivity` to its launch identity, and the baseline and candidate
   `apiLevel` values to two actual, different APIs. Confirm that `imageTag` and
   `abi` select images supported by your host. For iOS, set `ios.appPath` to a
   Simulator-built `.app`, set `bundleId` and `deviceType`, and select two
   installed `runtimeVersion` values. Relative app paths resolve beside the
   config file.
3. Use distinct, disposable virtual target names. Android launches with a data
   wipe and provisioning can recreate named AVDs or simulators.
4. Copy `scenarios/core_navigation.json` to `scenarios/test-navigation.json`.
   Give the scenario a unique `name` and replace sample locators and assertions
   with ones for your app. Start with
   a launch checkpoint, one navigation step, and a destination checkpoint.
   Review each action because scripted scenarios do not apply crawler deny
   rules. Use disposable test accounts and set credential environment variables
   in the launching shell if required. The tool does not load `.env` files.

[Configuration](CONFIGURATION.md) · [Scenario format](SCENARIOS.md)

## Local dashboard

From the repository root, start the dashboard.

```bash
./scripts/osdiff.sh dashboard --open
```

On Windows, run `.\scripts\osdiff.ps1 dashboard --open`. The command prints the
loopback URL. Keep that terminal running while using the dashboard. Add
`--port 8766` if the default port 8765 is already in use.

1. In **Test type**, select **Android** or **iOS** and choose the kind of
   comparison.
2. In **Apps and devices**, select the baseline and candidate. For **Two apps on
   one device**, choose a connected or booted device and select both installed
   variants. For **One app on two phones**, choose the phones and the app
   from the baseline phone. Both phones need the same app version and build and
   a verified difference in OS release, build, or patch. For **Two virtual OS versions**, select two installed OS images or Simulator runtimes
   and enter a local APK or Simulator `.app` path. Both Android images must use
   the same image variant. For **App against Figma**, choose one
   installed app. You can choose an installed app by name or enter its package
   or bundle ID.
3. In **Inputs**, choose **Map the baseline app** to capture screens and
   review the draft, or **Use scenario files** to choose existing JSON or Excel.
   Use **Browse files** to select one or more workbooks or JSON files on the
   dashboard computer. **Choose from project scenarios** searches the project's
   scenarios folder. Adjust the run order with the arrows and use **Remove**
   to exclude a file. If the local chooser is unavailable, expand **Paste file
   paths** and enter one path per line.
   In Figma mode, choose a procedure, an approved screen, or the open screen.
   Use **Browse folder** for a set of PNGs, or leave the folder blank when
   the workbook links to the designs. Expand **Design revision and manifest**
   for custom mappings. You can
   map before choosing a candidate. Local paths may be absolute or relative to
   the repository. Review the actions before running them on a test device.
   [Screen mapping and approval](SCREEN_MAPPING.md)
4. In **Run**, confirm the selected apps, devices, and scenario. Choose
   **Approve scenario and run** for a new map or **Start comparison** for a
   previously approved map or scenario file. Use **Compare with Figma** for
   design comparisons. Readiness can launch the app to verify setup. The
   already-open capture checks the foreground directly. Scripted comparisons
   relaunch preinstalled apps while preserving app data.
5. Follow the readiness checks and activity log. The dashboard opens **Results**
   when a report is available. Open the HTML or PDF there. Use **Saved results**
   to revisit older reports.

Use **Check setup only** in **Apps and devices** to diagnose device access,
installation, native launch, and Appium without choosing a scenario. To test one
installed app, choose **Two apps on one device** and fill in the baseline app.
For virtual OS versions, readiness checks local inputs and tooling and defers app
launch until provisioning.

Readiness can bring a selected installed app to the foreground. It does not
install the tested app or interact with its controls. If iOS blocks native
launch, confirm the intended App Store or internal build opens on the phone.
If only the Appium check is blocked, check WebDriverAgent signing and device
trust. For a missing Android app, install the intended build on that device
and sign in through Google Play if needed.

The same single-app check is available from the CLI.

```bash
./scripts/osdiff.sh check-readiness --mode compare-installed --platform android \
  --device DEVICE_SERIAL --app-id com.fujifilm.instaxBo19
```

The dashboard uses local files and a loopback Appium server. With the tools,
device images, apps, and test data in place, it can run offline. An app or
scenario that calls an online service still needs that service. Android virtual
tests need the SDK command-line tools to create tool-owned AVDs. iOS requires
macOS and Xcode. Pass a trusted local `--config` before `dashboard` to use
custom Appium and report settings.

**Install an app from the store** opens the official listing when internet access is
available. On Android it can also open the listing on a selected device where
Google Play is available. On iOS, use the numeric App Store listing ID and open
the link on the target iPhone. Complete any sign-in and installation in the
store. iOS Simulator tests use Simulator builds supplied locally.

Select **Refresh devices** after installing an app to reload the suggestions.
The picker uses the installed label, which can be shorter than the store
listing name. On Android it lists launchable third-party apps. Android SDK
Build Tools provide display names through AAPT2 when the label can be read.
When the name is unavailable, the package ID is still shown.

## Compare an installed app with Figma

![Dashboard showing the real mini Link Excel procedure and Android viewport matching at 320 dpi](images/dashboard-figma-excel.png)

The mini Link workbook supplied the Home and Settings PNG paths in column G.
The Fold captured Home at 720 × 1280 and Settings at 720 × 1452, both at 320 dpi,
then verified restoration of its original display overrides.

1. Export an approved Figma frame as an opaque PNG for each screen state you
   want to check. Set the scale so the PNG dimensions match the device viewport
   in pixels. Keep the revision, platform, appearance, locale, and test data
   consistent across exports and captures.
2. Use a JSON or Excel scenario to reach each screen. Add an assertion for a
   distinctive control and allow content to settle before capture. Use a
   checkpoint ID for each screen state.
3. In an Excel procedure, use **Figma PNG** (column G) to enter the image path on
   each checkpoint row. A simple filename such as `settings-menu.png`
   refers to an image in the workbook folder. For JSON procedures or per-screen
   crop, mask, or tolerance settings, use the [sample manifest](examples/figma-manifest.json).
   Set its `revision` and match each `scenario` and `checkpoint` to the procedure.
4. In the [local dashboard](#local-dashboard), choose **One app against Figma
   designs**, select the device and installed app, and choose how to reach the
   screen. Choose **Compare with Figma** once the selection is ready.

| Navigation | Inputs and behavior |
| --- | --- |
| Run a JSON or Excel procedure | Add the scenario files and select a **Figma PNG folder**, populate the Excel **Figma PNG** cells, or provide a manifest. If supplied, the manifest defines the mappings. The tool relaunches the app, executes the procedure, and captures the mapped checkpoints. |
| Choose a screen from an approved map | Use **Find approved screens**, select the screen name and route, then provide its PNG and revision. The tool replays that approved journey from launch and verifies arrival. If the screen is missing from the list, map and approve it first. |
| Capture the screen already open | Open the correct page and supply its name, PNG, and revision. The tool verifies that the foreground screen stays stable during capture. Use this for states that depend on a manual choice or printer preparation. |

### Compare all PNGs in a folder

1. Put 1–50 approved exports for the same revision directly in one local folder.
2. Choose **Run a JSON or Excel procedure** in Figma mode, add the procedures that
   reach the screens, and enter the path in **Figma PNG folder**.
3. Match each filename stem to a unique checkpoint ID. For example,
   `settings.png` maps to `settings`, regardless of letter case. To keep the
   original Figma filenames or resolve duplicate checkpoint IDs across procedures,
   map every PNG in the Excel **Figma PNG** column or a JSON manifest. When those
   mappings are supplied, they define which checkpoint goes with each PNG.
4. Select **Compare with Figma**. Open the run's HTML or PDF report to see the
   comparisons together. Unmapped, unreadable, or uncaptured PNGs are marked
   **INVALID**. Checkpoints with usable evidence still show their measured results.

For a folder run from the CLI, use `--design-folder` with one or more `--scenario`
arguments. For example, this procedure has checkpoints named `home` and `settings`,
paired with `home.png` and `settings.png` in `designs/exports`.

```bash
./scripts/osdiff.sh compare-design --platform android --device DEVICE_ID \
  --app-id com.example.app --scenario scenarios/app-tour.json \
  --design-folder designs/exports --design-revision "Approved revision"
```

### Viewport and comparison settings

For local Android procedures and approved routes, enable **Match the Android
viewport to the Figma reference**. The tool applies the expected screenshot size
before launching the app, then verifies that the original size and density were
restored. A procedure containing different screenshot sizes runs once at each
size with its matching checkpoints. Enter an optional density in dpi for the
Figma export scale. For example, a 2× export of a 360 × 640 frame uses 320 dpi.
The open-screen option uses the current viewport so it can preserve app state.
The run report records the applied viewport and restoration result.

The comparison uses the full screenshot by default. For a frame that excludes
system bars, set `screenshotSize` to the expected full capture dimensions
`[width, height]` and `crop` to `[left, top, right, bottom]` in screenshot
pixels. The right and bottom edges are exclusive. The resulting crop must
match the PNG dimensions exactly. A mismatch makes the checkpoint invalid.

You can set `ignoreRegions` to a list of rectangles in the same format, measured
from the cropped viewport. Keep them narrow and cover at most 25% of the viewport.
They appear in gray in the combined image and are excluded from the changed-pixel
ratio. For captures with a configured privacy mask, use the corresponding
comparison ignore region when it overlaps the viewport.
For a single PNG in the dashboard, use **Ignore top edge** and **Ignore bottom
edge** for status or navigation bar pixels. The combined strips can cover up to
25% of the reference height.

The default `maxChangedRatio` is 0.005 (0.5%). Calibrate it with a known-good
capture and an intentional layout or content change. PASS covers the explicitly
mapped visual checkpoints. Missing capture evidence and failed scenario execution
make the run invalid. The HTML, PDF, and image artifacts stay in the local run
folder. The comparison uses the saved PNGs offline.

The same workflow is available from the CLI:

```bash
./scripts/osdiff.sh compare-design --platform android --device DEVICE_ID \
  --app-id com.example.app --scenario scenarios/settings.json \
  --design-manifest designs/manifest.json --viewport match --density 320
```

For a named screen, use `--approved-map PATH --screen-name "Settings"` with
`--reference-png PATH --design-revision "Approved revision"`. For an already-open
page, use `--current-screen --screen-name "Settings"` and the same PNG and
revision flags.

## 3. Run the scenario

```bash
./scripts/osdiff.sh --config config/test-local.json run --platform android --scenario scenarios/test-navigation.json --open
```

Switch to `--platform ios` for a configured Simulator pair on macOS.
Put the global `--config` before `run`. Pass the scenario explicitly so the
tool runs only the intended file. Keep account data, locale, orientation,
display settings, and device profiles comparable across both targets. The
virtual workflow uses the same supplied binary path for both phases. Record
the binary identity and confirm the actual OS identities before drawing an
OS differential conclusion.

## 4. Use an automatic workflow when appropriate

### Virtual discovery

Use this mode to discover paths on the baseline and replay them on the candidate
with a disposable app and test state. Keep `crawler.safeMode` enabled. The
known shared-locator defect can still target a blocked control, so use an
isolated environment where actions cannot reach printers or other hardware,
payment services, or production data. Pairing, Bluetooth connections, printing
and reprinting, firmware, purchases, and destructive actions are outside
automatic safe-mode scope.

```bash
./scripts/osdiff.sh --config config/test-local.json auto-run --platform android --open
```

This command uses the app and OS settings from step 2. For a one-off virtual
run, `--app`, `--baseline-os`, and `--candidate-os` override those settings.
[Automatic discovery](AUTO_DISCOVERY.md) · [Configuration](CONFIGURATION.md)

### Physical store builds

These command templates document the workflow for use after the applicable safety
defects are fixed and verified. The current baseline has no physical-device
validation. Prepare two dedicated phones of the same platform. Use the same
store app ID, exact marketing version, and exact build on both phones. Disable
automatic updates during the test, prefer the same hardware model, and match
environment settings. Verify a positive OS release/build/patch difference
from available evidence on both devices. Check app version/build again after
execution. Keep device identifiers private.

Authorize Android devices over ADB. For iOS, use macOS, trust both phones,
enable Developer Mode, and prepare XCUITest/WebDriverAgent signing. Use
`doctor --mode market` for the selected platform, then list the devices.
The listing supplies targeting IDs and does not validate the installed app.

```bash
./scripts/osdiff.sh doctor --mode market --platform android
./scripts/osdiff.sh list-real-devices
```

Replace the example app ID and device placeholders. Market mode uses the
preinstalled store binaries. Do not supply an APK, IPA, Simulator `.app`, or
any reset hook that replaces a store binary.

```bash
./scripts/osdiff.sh --config config/test-local.json market-run --platform android --app-id com.fujifilm.instaxminiLink --baseline-device OLD_SERIAL --candidate-device NEW_SERIAL --open
```

```bash
./scripts/osdiff.sh --config config/test-local.json market-run --platform ios --app-id com.example.app --baseline-device OLD_UDID --candidate-device NEW_UDID --ios-app-store-confirmed --open
```

Supply `--ios-app-store-confirmed` only after confirming both installs came
from the App Store. Android's default reset clears target app data and
permissions between paths while preserving the binary. Physical iOS relaunch
keeps app data and yields partial coverage for branched exploration unless a
verified external reset restores equivalent test state. Simulator reinstall
is a virtual-device operation. [Market-mode details](REAL_DEVICE_MARKET_MODE.md)

## 5. Review the report and preserve evidence

Open the HTML path printed by the tool, usually
`runs/<run-directory>/report/index.html`. You can also reopen an existing report.
To open the latest report directly from disk, use `latest-report.html` in the
repository root. The tool updates the shortcut at the end of each run.
Each run also prints the path to `report/test-details.pdf`. The PDF combines
the app and OS details, checkpoint outcomes, and comparison images in one file.
For an existing Python environment, install the current `requirements.txt`
to pick up the PDF dependency.

```bash
./scripts/osdiff.sh open-report runs/RUN_DIRECTORY/report/index.html
```

| Exit code | Meaning |
| --- | --- |
| `0` | Reported PASS or REVIEW |
| `1` | Setup, configuration, or execution error |
| `2` | Reported High or Critical regression |
| `3` | Invalid comparison or incomplete automatic coverage |
| `130` | Cancelled |

Read `summary.json` for the status and `comparison.json` for individual
findings. Inspect the screenshots, hierarchy, action traces, and scenario
summaries for failed assertions, failed steps, and missing checkpoints.
Within each run's `report/` directory, `screen-captures/` contains the original
stored screenshots and `screen-comparisons/` contains one combined
`comparison.png` per matched checkpoint. Its third panel highlights detected
changes in magenta. Use **Open combined comparison image** in the HTML report
to open the PNG for that checkpoint.
For automatic runs, check `coverage.json` and the candidate replay record for
blockers, limits, failures, and reset evidence on both sides. For market runs,
also check `device-provenance.json` against the verified app and OS identities.
For Figma runs, check the design revision, capture dimensions, density when
overridden, applied masks, and the individual threshold. A mismatch in app
content can account for a substantial changed-pixel ratio.

![Mini Link Settings comparison showing the Japanese design, English app capture, and differences in magenta](images/figma-diff-fixture.png)

Mini Link Settings measured **8.13% changed pixels** against a **0.50%**
threshold. The supplied reference shows Japanese text, a connected-printer
indicator, and version 5.4.0. The English capture shows a disconnected printer
and version 7.1.1. The overlay identifies those differences and changes in
row spacing. [Mini Link test evidence](MINI_LINK_VALIDATION.md)
Count skipped, blocked, and failed branches as incomplete. A PASS label or
exit zero alone cannot support compatibility sign-off on this baseline.
[Artifact reference](ARTIFACTS.md)

Keep the run folder private. It can contain sensitive screenshots, hierarchy,
traces, and errors. Use `artifactPrivacy.sensitiveRegions` for screenshot
redaction before storage and keep generated runs, binaries, credentials, and
raw device IDs out of Git. [Privacy configuration](CONFIGURATION.md#evidence-and-privacy)
