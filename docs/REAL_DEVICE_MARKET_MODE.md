# Physical devices and market-installed builds

## Contract

`market-run` compares two physical targets with the same application ID, exact
marketing version, and exact build. Its normal runtime contains no app binary:
`preinstalled=True`, `noReset=True`, `appPath=None`. Shared Appium options omit
the `app` capability. The operator installs from Google Play/App Store beforehand.
Never add sideloading, upgrade/downgrade, reinstall, or OS modification to this path.

With `--scenario`, `market-run` runs the supplied JSON or Excel procedure on both devices
after preflight. The app is relaunched with its data intact. The local dashboard
uses this scripted path. The CLI without scenarios uses automatic discovery
and replay.

## Preflight data

```mermaid
flowchart TD
    Targets["Two connected physical phones"] --> SameApp{"Same store app ID, version and build?"}
    SameApp -->|No| Block["Block OS comparison"]
    SameApp -->|Yes| OS{"Verified OS release, build, API, or patch difference?"}
    OS -->|No| Block
    OS -->|Yes| Policy["Check store origin and environment policy"]
    Policy -->|Pass| Journey["Run the scenario or automatic discovery"]
    Journey --> Verify["Recheck the installed build and OS after each target finishes"]
    Verify -->|Evidence changed or unavailable| Block
    Verify -->|Verified| Report["Generate comparison and reports"]
    Policy -->|Blocked| Block
```

The Pixel 10 Pro Fold and Pixel 10 both had mini Link 7.1.1 (411) from Google
Play. Both also reported Android 17, API 37, security patch 2026-10-05, and
build `CP3A.261005.005/16271449`. Scripted and automatic market runs returned
`INVALID` at preflight. Font scale, density, and display size also differed.
[Mini Link test evidence](MINI_LINK_VALIDATION.md)

![Market-run preflight report for the two Pixels with the same OS build](images/mini-link-market-gate.png)

Android probes authorization, emulator indicators, installation, package
versionCode/versionName, installer-source metadata, launch activity, manufacturer,
model, OS release/API/patch/fingerprint, and comparable environment facts.
Each probe targets the supplied serial. ADB uses the configured or standard
Android SDK location, with PATH as a fallback.

iOS uses a temporary XCUITest session for device metadata and `mobile: listApps`
with `returnAttributes`. Version/build are machine-read; App Store origin is
operator attestation with `--ios-app-store-confirmed`. The probe quits its session.
The market gate requires positive physical identity. If Appium does not declare
the session type, the tool matches the selected device against Xcode's physical
iOS inventory. Unknown device type blocks the comparison.

`validate_market_pair` rejects equal device IDs, platform/app mismatch, unavailable
or unequal app version/build, missing evidence of an OS difference, unverified origin, and policy
violations. Same model is optional; comparable environment values are required
to match by default. Unknown environment fields are skipped. An OS release, API,
patch, or build difference must be observed in a field known on both targets.
The tool rechecks each device's version, build, OS identity, and market origin
after capture. A changed or unavailable identity produces INVALID while keeping
the collected comparison evidence.

## Reset strategy

| Environment | Default | What changes |
| --- | --- | --- |
| Physical Android | `android_clear_data` | Target data/permissions via serial-specific `pm clear`; binary preserved |
| Physical iOS | `relaunch` | Process only; data is not cleared and reset is non-deterministic |
| iOS with external hook | `reset_command` | Operator-defined data reset; trusted on exit zero |

Relaunch-only automatic coverage is partial. Complete automatic coverage requires
deterministic reset evidence on both devices. App-data reset affects only app
state on the phone. Prepare dedicated accounts and seed data before testing the
automatic path. [Prerequisites](PREREQUISITES.md) · [Test data preparation](TEST_DATA_PREPARATION.md)

A hook is configured as an argument array, not shell text:

```json
{"iosResetCommand": ["/absolute/path/reset-test-state", "--udid", "{udid}", "--bundle", "{appId}"]}
```

The executable must exist and must preserve the store binary. `{udid}` and
`{appId}` are expanded with Python format substitution. Timeout comes from
`crawler.resetTimeoutSeconds`. No generic reset utility is supplied by this project.

## Safety and privacy

Keep safe mode enabled for INSTAX and other companion apps. Pairing, connections,
Bluetooth, printing/reprinting, firmware, payments, and destructive actions are
excluded by policy. Safe-mode replay checks the live target before clicking and
stops at external apps or system prompts.
Review explicit scenarios separately for hardware operations.

Scripted Android `market-run` uses the selected launch activity on each device.
`--app-activity` overrides the launcher activity discovered for the installed
app. Appium starts the requested component and checks that the app is foreground.
[UiAutomator2 activity launch](https://github.com/appium/appium-uiautomator2-driver#mobile-startactivity)

Persisted provenance masks and hashes the primary device ID and omits raw installer
output. Traces and errors redact configured values. Screenshot masks are opt-in
and artifact permissions follow the local filesystem. Keep artifacts private and
use non-personal accounts and data.

## Actual acceptance evidence

Record exact tested commit, dependency/driver versions, private target IDs,
store app/version/build, verified OS/build/patch, model/environment, launch,
reset, discovery, replay, capture, and report/exit-code outcomes. Verify the app
binary/build stays unchanged through the run. Full paired physical-market
acceptance remains pending. The Mini Link+ physical Android spot check covered a
single-app Figma capture and display restore. [Evidence scope](DEVELOPER_GUIDE.md#testing-and-evidence) · [Quick start](QUICKSTART.md)
