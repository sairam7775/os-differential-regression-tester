# UI review prerequisites and setup

Use a dedicated test phone, emulator, or simulator. Start from the repository root.
The [quick start](QUICKSTART.md) takes you from setup to your first comparison.

## Workstation

| Component | What to prepare |
| --- | --- |
| Host | Use macOS, Windows, or Linux for Android. Use macOS with Xcode for iOS. |
| Python | Install Python 3.10 or newer. The setup scripts create the project's `.venv` and install [Python dependencies](../requirements.txt), including Excel and PDF support. |
| Node and npm | Use Node 20.19+ on the 20.x line, 22.12+ on the 22.x line, or 24 and newer. Use npm 10 or newer. |
| Appium | The setup scripts install the server and drivers in `.node` and `.appium` with versions from [tool-versions.json](../config/tool-versions.json). The driver is UiAutomator2 for Android or XCUITest for iOS. |
| Browser and storage | Use a local browser and a writable checkout. Allow space for the device runtimes and private `runs/` artifacts. The dashboard defaults to `127.0.0.1:8765` and Appium to `127.0.0.1:4723`. |
| Network | Package installation and downloading drivers, SDKs, OS images, or store apps need network access. The dashboard and PNG comparison run locally after setup. The app and the workflows you test may still use network services. |

### macOS or Linux

```bash
python3 --version
node --version
npm --version
./scripts/setup-local.sh
./scripts/osdiff.sh doctor --mode market --platform android
./scripts/osdiff.sh dashboard --open
```

### Windows PowerShell

```powershell
python --version
node --version
npm --version
.\scripts\setup-local.ps1
.\scripts\osdiff.ps1 doctor --mode market --platform android
.\scripts\osdiff.ps1 dashboard --open
```

For virtual targets use `doctor --mode virtual`. On macOS, use
`--platform ios` to check Xcode and the installed iOS driver. Review the complete
setup output for dependency errors before using `doctor`. If Windows resolves
`python` to a Store alias, choose an installed Python interpreter first.

## Android

1. Install a JDK compatible with the pinned UiAutomator2 driver and Android SDK
   Platform-Tools. Set `JAVA_HOME` if your shell cannot resolve the JDK. macOS
   can discover an installed JDK automatically.
2. Use the Android Studio SDK location or set `ANDROID_SDK_ROOT` or
   `ANDROID_HOME` for a custom SDK. For virtual testing, also install Android
   SDK Command-line Tools, Android Emulator, and the required system images.
   Choose images matching the host architecture. For a dashboard comparison
   across two Android OS versions, install both API levels under the same image
   variant and ABI.
3. For a physical phone, enable Developer options and USB debugging. Connect
   with a data-capable cable, unlock the phone, and accept the debugging prompt.
   Run `adb devices -l` when ADB is on PATH, or run
   `./scripts/osdiff.sh list-real-devices`. In the dashboard, use
   **Refresh devices** after reconnecting.

[Android Developer options](https://developer.android.com/studio/debug/dev-options) · [ADB](https://developer.android.com/tools/adb) · [UiAutomator2 requirements](https://github.com/appium/appium-uiautomator2-driver#requirements)

## iOS

1. Install full Xcode and select it as the active developer directory. Check
   `xcodebuild -version` and `xcode-select -p`.
2. For Simulator, install the required iOS runtimes and use a Simulator-built
   `.app` for virtual OS comparisons. For a workflow that uses an installed app,
   boot the selected Simulator and install the test app before refreshing the
   dashboard.
3. For a physical iPhone, trust the Mac, enable Developer Mode, and prepare
   signing and provisioning for Appium's WebDriverAgent. Keep the phone unlocked.
   Verify it in Xcode and run the dashboard readiness check with your selected
   app. A driver installation or a device listing alone cannot verify an Appium
   session.

[Xcode device setup](https://developer.apple.com/documentation/xcode/running-your-app-on-simulated-or-physical-devices) · [Developer Mode](https://developer.apple.com/documentation/xcode/enabling-developer-mode-on-a-device) · [XCUITest device preparation](https://appium.github.io/appium-xcuitest-driver/latest/real-device-config/)

## Inputs by workflow

| Workflow | Inputs before starting |
| --- | --- |
| Two apps on one device | A connected or booted device and two installed app variants with distinct package or bundle IDs. Prepare equivalent app state and a shared journey. |
| One store app on two phones | Two physical devices, the same store app ID and exact version/build, and a verified OS release, build, API, or patch difference. Prepare comparable environment settings. Confirm App Store origin for iOS. |
| One app on two virtual OS versions | A trusted APK or Simulator `.app`, two installed OS runtimes, and a scenario or baseline map. For equivalent runs use the same app binary. |
| One app against Figma designs | An installed app and approved opaque PNGs. Choose a JSON/Excel procedure, a named route in an approved map, or the already-open screen. For Excel, column G can carry the reference paths. For JSON, prepare the design manifest. |
| Map baseline screens | One reachable baseline and identifiable native UI. Keep the phone accessible for prompts. Start from launch for replayable routes, or choose keep-open for observations from the current screen. |

Use **Check setup only** after choosing the targets. Readiness can launch the
app to verify automation. **Capture the screen already open** verifies the
foreground during capture and preserves that screen.

## Resolve a setup blocker

```mermaid
flowchart TD
    Refresh["Refresh devices"] --> Visible{"Is the target listed?"}
    Visible -->|Yes| Probe["Select the app and check readiness"]
    Visible -->|No| Platform{"Which platform?"}
    Platform -->|Android| Adb["Check ADB, USB authorization, and cable"]
    Platform -->|iOS| Xcode["Check Xcode, trust, and Developer Mode"]
    Adb --> Refresh
    Xcode --> Refresh
    Probe --> Verified{"Appium session verified?"}
    Verified -->|Yes| Scenario["Continue to the scenario"]
    Verified -->|No| Fix["Resolve the failing readiness check"]
    Fix --> Probe
```

For example, if ADB reports `unauthorized`, unlock the phone, accept the
USB-debugging prompt, and select **Refresh devices** before checking readiness.

| Symptom | Action |
| --- | --- |
| Android shows unauthorized | Unlock the phone and accept the USB debugging prompt, then refresh the device list. |
| Android is offline or absent | Reconnect via a data-capable cable, check ADB and your SDK path, then refresh. Check another USB port if the transport stays offline. |
| iPhone absent or session fails | Check host trust, Developer Mode, Xcode device visibility, and WebDriverAgent signing. |
| OS version missing from the virtual selector | Install its platform image or Simulator runtime, then refresh. For Android, check that both versions share an image variant and ABI. |
| A tool command cannot import a dependency | Run the project setup again with the intended interpreter and inspect install errors. Use the repository wrapper or its `.venv`. |
| App missing from the picker | Select and authorize the correct device, confirm the app is installed there, and refresh. Enter the package or bundle ID if the device exposes no friendly app name. |
| Dashboard port occupied | Start with another local port, such as `./scripts/osdiff.sh dashboard --port 8766 --open`. |

Next, [prepare app state and test data](TEST_DATA_PREPARATION.md) and follow the
[usage procedure](USAGE_PROCEDURE.md).
