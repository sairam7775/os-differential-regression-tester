# Usage procedure — v0.5.0

Start with a scripted scenario on disposable virtual devices. Use the same
test app binary on a known baseline OS and the candidate OS you want to assess.
To compare two apps already installed on the same device, use the
[same-device workflow](#compare-two-installed-apps-on-one-device) after setup.
Review the unresolved crawler, privacy, and evidence defects before running
automatic comparisons.
[Baseline assessment](BASELINE_ASSESSMENT.md)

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
  --baseline-app-id com.example.baseline --candidate-app-id com.example.candidate \
  --scenario scenarios/test-navigation.json --open
```

For iOS, use `--platform ios --device DEVICE_UDID` and supply the bundle IDs.
Repeat `--scenario` for each journey to compare. The tool checks both installs
before executing the scenarios sequentially in one Appium session. It uses the
existing comparison thresholds, includes native text and values in hierarchy
matching, and ignores the two expected Android package prefixes on resource
IDs. Raw hierarchy artifacts retain the original IDs.

The report labels the baseline and candidate apps and records the shared OS
version when Appium provides it. Results cover the supplied journeys on that
device and its prepared state. For an SDK migration, record which SDK settings
each variant was built with from your build pipeline. The command identifies
apps by their installed IDs and has no SDK metadata check.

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

1. Select **Android** or **iOS** and choose the comparison workflow.
2. For **Two installed apps**, choose a connected or booted device, then start
   typing an installed app name in **Baseline app** or **Candidate app**. The
   suggestions show the actual app ID beside the name when needed. You can
   also enter either ID directly. Both apps use the device’s current OS.
   For **Virtual OS versions**, choose two installed OS images or Simulator
   runtimes and enter a local APK or Simulator `.app` path. Both Android OS images
   must use the same image variant. For **Physical devices**, select two connected
   phones and choose the store app by name from the baseline phone, or enter
   its ID. Both phones need the same app version and
   build and a verified difference in OS release, build, or patch.
3. Add one or more local scenario JSON files, or choose **Map app screens** to
   generate a draft scenario from the baseline. You can review the reached screens,
   screenshots, controls, and gaps, then approve the generated scenario from the
   dashboard. [Screen mapping and approval](SCREEN_MAPPING.md)
   Local scenario paths may be absolute or relative to the repository. Review
   scenario actions before starting a test.
   All three dashboard workflows use explicit scenarios. The physical workflow
   relaunches the preinstalled apps while preserving app data.
4. Select **Check readiness** to test device access, installation, native
   launch, and Appium on the selected devices. To diagnose one app, use **Two
   installed apps** with a single app ID. A readiness check does not need a
   scenario. The physical-device workflow checks app version and build parity
   and verified OS difference. For virtual OS versions, readiness checks
   local inputs and tooling, then defers app launch until the run provisions
   the devices.
5. Select **Start comparison**. The dashboard repeats readiness on the current
   selection and stops at any setup blocker. Follow **Run activity** for status
   and messages. **Run results** opens completed reports and PDFs.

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

**Prepare a store app** opens the official listing when internet access is
available. On Android it can also open the listing on a selected device where
Google Play is available. On iOS, use the numeric App Store listing ID and open
the link on the target iPhone. Complete any sign-in and installation in the
store. iOS Simulator tests use Simulator builds supplied locally.

Select **Refresh devices** after installing an app to reload the suggestions.
The picker uses the installed label, which can be shorter than the store
listing name. On Android it lists launchable third-party apps. Android SDK
Build Tools provide display names through AAPT2 when the label can be read.
When the name is unavailable, the package ID is still shown.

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
./scripts/osdiff.sh --config config/test-local.json market-run --platform android --app-id com.example.app --baseline-device OLD_SERIAL --candidate-device NEW_SERIAL --open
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
Count skipped, blocked, and failed branches as incomplete. A PASS label or
exit zero alone cannot support compatibility sign-off on this baseline.
[Artifact reference](ARTIFACTS.md)

Keep the run folder private. It can contain sensitive screenshots, hierarchy,
traces, and errors. Use `artifactPrivacy.sensitiveRegions` for screenshot
redaction before storage and keep generated runs, binaries, credentials, and
raw device IDs out of Git. [Privacy configuration](CONFIGURATION.md#evidence-and-privacy)
