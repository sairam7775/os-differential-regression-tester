# Configuration reference — v0.5.0

The valid JSON example is `config/local-config.json`. JSON does not allow comments;
this reference and its existing notes fields explain data without changing defaults.
TOOL_MANIFEST.json is informational feature/evidence metadata, not runtime policy.
Tool-local Appium/driver version pins are in tool-versions.json; Python dependency
ranges remain in requirements.txt. VERSION and osdiff.VERSION remain 0.5.0.

## Loading and override rules

The CLI reads config and resolves relative app paths beside the config file.
Environment variables/user-home syntax in paths is expanded. Explicit --scenario
arguments resolve from cwd; wrappers first change cwd to the repository root.
.env files are not automatically loaded. Set test credential environment variables
in the launching process; do not put actual secrets into JSON or public artifacts.

Global --config precedes the subcommand:

```bash
./scripts/osdiff.sh --config config/project.json market-run --platform android \
  --app-id com.example.app --baseline-device OLD_SERIAL --candidate-device NEW_SERIAL
```

These examples show how three relative paths resolve within the checkout.

| Input | Base directory | Resolved path inside the checkout |
| --- | --- | --- |
| `android.appPath: "../apps/example.apk"` in `config/project.json` | Directory containing the JSON config | `apps/example.apk` |
| `--scenario scenarios/settings.xlsx` with the repository wrapper | Checkout root | `scenarios/settings.xlsx` |
| `designs/settings.png` in the worksheet's **Figma PNG** column | Directory containing `scenarios/settings.xlsx` | `scenarios/designs/settings.png` |

Market app/device IDs come from required CLI flags, not virtual android/ios app
fields. --require-same-model can strengthen model policy; it cannot weaken a true
config value. --allow-android-installer replaces the configured installer list.
The explicit unsafe crawl flag disables keyword filtering but is unsuitable for
the automatic safe-mode business workflow. No flag can waive app version/build equality.

Auto-run `--app` overrides its virtual binary and clears the sample identity.
The tool reads the identity from the binary or the Appium session. Supply
`--app-package` or `--bundle-id` with `--app` if it cannot verify that identity.
Without `--app`, edit the app identity in the JSON configuration.
--baseline-os/--candidate-os override virtual API/runtime values; --device-type
overrides the iOS simulator profile. Run mode uses config plus explicit scenario files.
Both virtual commands require evidence of a difference in the booted OS targets.
Equal or unverified OS identity blocks comparison and saves an INVALID report.
A requested platform skipped by the host or configuration also makes the run INVALID.

All scripted modes record failed assertions and actions in the final verdict.
`continueOnFailure` allows more evidence to be collected after a failed action.
The dashboard enables `strictScenarioEvidence` on virtual targets. Strict execution
stops immediately on failed checkpoint assertions and verifies `terminate_app`.

Values are loosely validated dictionaries. Choose positive limits, non-negative
seconds, 0..1 comparison fractions, valid regexes, and trusted path/identifier strings;
the baseline does not fully enforce those constraints. Unknown input is not proof
of a valid comparison. See BASELINE_ASSESSMENT.md for concrete gaps.

## Shipped fields and defaults

| JSON path | Example default | Meaning / limitation |
| --- | --- | --- |
| `projectName` | `"My Mobile App"` | Display name in report HTML; informational, not an app identifier. |
| `appium.serverUrl` | `"http://127.0.0.1:4723"` | Existing Appium URL or local auto-start target. Baseline readiness checks only HTTP 200; custom base-path/TLS/address support is incomplete. |
| `appium.startupTimeoutSeconds` | `30` | Seconds allowed for owned server startup; independent of device boot, reset, and element timeouts. |
| `appium.logLevel` | `"error"` | Appium server verbosity; higher levels can increase sensitive log exposure. |
| `appium.saveServerLog` | `false` | Retain owned server log after attempted literal redaction when true; default false removes it on normal cleanup. |
| `appium.sensitiveEnvNames` | `["TEST_USER_EMAIL", "TEST_USER_PASSWORD"]` | Nonempty environment values are collected for log, hierarchy, and structured evidence redaction. |
| `android.enabled` | `true` | Include Android in virtual run/auto-run and doctor selection; market-run uses its explicit platform argument. |
| `android.appPath` | `"../apps/app-debug.apk"` | Virtual APK path, resolved relative to this config directory. ../apps points to the tool-root apps directory. Not used as a market binary. |
| `android.appPackage` | `"com.example.mobile"` | Virtual target package ID; override/inference behavior differs when auto-run --app is supplied. |
| `android.appActivity` | `".MainActivity"` | Virtual launch activity; use verified app metadata rather than the sample MainActivity. |
| `android.imageTag` | `"google_apis"` | Android SDK system-image flavor used when provisioning virtual devices. |
| `android.abi` | `"x86_64"` | Virtual image ABI; must match the available SDK image and host emulator support. |
| `android.deviceProfile` | `"pixel"` | avdmanager device profile for named virtual devices. |
| `android.autoGrantPermissions` | `false` | Appium permission capability for virtual runtime; market runtime sets false to retain explicit permission flows. |
| `android.noReset` | `false` | Appium session reset intent in virtual modes; independent of crawler resetStrategy between paths. |
| `android.recreateDeviceEachRun` | `true` | Recreate named AVD when true. Emulator launch still uses -wipe-data even when reusing an AVD. |
| `android.localOnly` | `false` when omitted | Require an installed Android system image and skip SDK downloads. Enabled for dashboard virtual runs. |
| `android.baseline.apiLevel` | `"REPLACE_WITH_OLD_STABLE_API"` | Baseline Android API value; replace the sample placeholder with an installed/installable API number. |
| `android.baseline.avdName` | `"OSDIFF_ANDROID_BASELINE"` | Owned baseline AVD name; provisioning can delete/recreate that virtual target. |
| `android.candidate.apiLevel` | `"REPLACE_WITH_NEW_API"` | Candidate API value; runtime verifies the booted emulator's actual API. |
| `android.candidate.avdName` | `"OSDIFF_ANDROID_CANDIDATE"` | Owned candidate AVD name; use a distinct name from baseline. |
| `android.autoResetStrategy` | `"android_clear_data"` | Virtual automatic branch reset; android_clear_data clears target data/permissions while preserving the supplied installation. |
| `ios.enabled` | `true` | Include iOS in virtual selection/doctor. All-platform virtual runs currently skip iOS on non-macOS hosts. |
| `ios.appPath` | `"../apps/MyApp.app"` | Virtual Simulator .app bundle path; not a physical-device IPA. Resolved beside the config file. |
| `ios.bundleId` | `"com.example.mobile"` | Virtual app bundle ID for launch/reset; replace sample identity. |
| `ios.deviceType` | `"iPhone 16"` | Exact Xcode simulator device-type name available on the host. |
| `ios.noReset` | `false` | Appium virtual-session reset capability, independent of branch reset strategy. |
| `ios.recreateDeviceEachRun` | `true` | Delete/recreate matching named simulators when true; wrong-runtime same-name devices can be deleted even when false. |
| `ios.baseline.runtimeVersion` | `"REPLACE_WITH_OLD_STABLE_IOS"` | Replace placeholder with a known installed baseline iOS simulator runtime version. |
| `ios.baseline.simulatorName` | `"OSDIFF_IOS_BASELINE"` | Owned baseline simulator name. |
| `ios.candidate.runtimeVersion` | `"REPLACE_WITH_NEW_IOS"` | Known installed candidate runtime; exact version is preferred over a name substring. |
| `ios.candidate.simulatorName` | `"OSDIFF_IOS_CANDIDATE"` | Owned candidate simulator name, distinct from baseline. |
| `ios.autoResetStrategy` | `"ios_simulator_reinstall"` | Virtual-only ios_simulator_reinstall uninstalls/reinstalls the supplied .app between paths; never use for market binaries. |
| `comparison.checkpointSettleSeconds` | `0.25` | Scenario checkpoint settling after readiness assertions; individual checkpoint settleSeconds overrides it. |
| `comparison.pixelThreshold` | `18` | Per-channel 8-bit pixel difference cutoff after optional blur; changed pixels exceed this threshold. |
| `comparison.visualBlurRadius` | `0.6` | Gaussian blur radius in pixels for measurements; highlighted overlay uses unblurred pixels. |
| `comparison.changedPixelRatioWarning` | `0.01` | Changed-pixel fraction at/above this threshold scores visual REVIEW unless a higher risk applies. |
| `comparison.changedPixelRatioFailure` | `0.05` | Changed-pixel fraction at/above this threshold scores a High visual change. |
| `comparison.meanDifferenceWarning` | `0.015` | Normalized mean channel difference threshold (0..1) for REVIEW. |
| `comparison.durationRegressionFactor` | `1.75` | Candidate duration multiplier relative to a positive baseline; extra-seconds threshold must also pass. |
| `comparison.minimumDurationRegressionSeconds` | `1.0` | Minimum absolute candidate-minus-baseline seconds, used with the duration factor. |
| `comparison.hierarchyChangeWarningRatio` | `0.15` | Multiset hierarchy difference fraction triggering REVIEW; not a semantic missing-control guarantee. |
| `comparison.hierarchyAttributes` | See shipped JSON | Attributes used for hierarchy signatures, including native text and value. |
| `comparison.semanticAttributes` | `["text", "label", "content-desc", "value", "enabled", "checked", "selected"]` when omitted | A change to these fields independently triggers REVIEW. Use the ignore patterns for expected dynamic values. |
| `comparison.hierarchyIgnoreValuePatterns` | `[]` | Case-sensitive Python regex replacements for dynamic hierarchy values before comparison. |
| `comparison.ignoreRegions` | see shipped JSON | Per-platform comparison masks. These do not redact stored screenshots or report originals. |
| `crawler.safeMode` | `true` | Verify app foreground, live control identity, and deny policy before interacting. |
| `crawler.maxScreens` | `120` | Baseline unique-state limit; reaching configured thresholds conservatively makes coverage partial. |
| `crawler.maxDepth` | `12` | Maximum action-path depth from reset launch; action-bearing frontier at this depth makes coverage partial. |
| `crawler.maxActionsPerScreen` | `24` | Cap retained actions after sorting; excess actions are recorded as truncation blockers. |
| `crawler.maxTotalPaths` | `800` | Limit attempted baseline paths, including duplicates and failures. |
| `crawler.enableScrolling` | `true` | Queue one whole-window downward swipe when native scrollable content is recognized; no container/back/upward traversal proof. |
| `crawler.screenMapNavigation` | `{}` when omitted | Additional navigation locators by baseline app ID for the screen map. An optional `label` names the action in the map. An optional `pager` scopes the locator to screens exposing that Android ViewPager resource ID. The deny policy still applies. [Screen mapping](SCREEN_MAPPING.md#app-specific-navigation-controls) |
| `crawler.screenMapPagerButtons` | `{}` when omitted | Maps an app's Android ViewPager resource IDs to native button resource IDs for `swipe_left` or `swipe_right`. When the eligible button reaches another state, the map leaves the equivalent swipe unexplored. A missing, failed, or ineffective button leaves the swipe available. |
| `crawler.screenMapLaunchTimeoutSeconds` | `20` when omitted | Time the screen map and approved replay wait after relaunch for the app's native controls. A launch that stays on a splash screen or has no native controls is blocked. |
| `crawler.settleSeconds` | `0.6` | Fixed waits around launch/action/capture; included in current wall-clock action measurements. |
| `crawler.afterInputSettleSeconds` | `0.3` | Pause after filling inputs before refreshing source for discovered/candidate checkpoint capture. |
| `crawler.denyKeywords` | array (21 entries); see shipped JSON | Case-insensitive Python regexes checked against selected labels/locator values; deny takes precedence over allow metadata. |
| `crawler.allowKeywords` | `["\\ballow\\b", "\\bwhile using\\b", "\\bok\\b", "\\bcontinue\\b", "\\bnext\\b", "\\bcancel\\b", "\\bnot now\\b"]` | Retained compatibility metadata; currently does not whitelist actions or override denies. |
| `crawler.autoInputRules` | array (2 entries); see shipped JSON | Ordered pattern/env or pattern/value dictionaries; first matching rule supplies input. Prefer environment references and dedicated data. |
| `crawler.fingerprintAttributes` | `["type", "class", "name", "label", "value", "text", "resource-id", "content-desc", "enabled", "clickable", "scrollable"]` | Tree attributes used to discover distinct states; text/value are included by default. |
| `crawler.fingerprintIgnorePatterns` | `["\\b\\d{1,2}:\\d{2}\\b", "\\b\\d{4}-\\d{2}-\\d{2}\\b"]` | Case-sensitive Python regexes replaced with a dynamic marker before fingerprinting; overbroad rules can merge distinct states. |
| `crawler.resetTimeoutSeconds` | `45` | Seconds allowed for each reset subprocess/hook; not a complete crawl/session timeout. |
| `crawler.allowedSystemPackages` | See shipped JSON | Per-platform additions to built-in system surfaces in automatic unsafe mode only. |
| `marketMode.androidAllowedInstallers` | `["com.android.vending"]` | Installer metadata packages accepted for Android origin policy; CLI --allow-android-installer replaces this list when supplied. |
| `marketMode.requireSameHardwareModel` | `false` | Require verified same model when true; false allows model differences with warnings and possible hardware confounding. |
| `marketMode.iosRequireAppStoreAttestation` | `true` | Enable early iOS CLI attestation requirement. Disabling this does not bypass later marketOriginVerified validation. |
| `marketMode.notes` | see shipped JSON | Informational explanation only; not consumed as runtime policy. |
| `marketMode.requireMatchingEnvironment` | `true` | Invalidate differing comparable values when true; missing values are currently skipped. |
| `marketMode.androidResetStrategy` | `"android_clear_data"` | Physical Android reset strategy, normally android_clear_data; use only strategies preserving the market binary. |
| `marketMode.iosResetStrategy` | `"relaunch"` | Physical iOS default relaunch is non-deterministic; branched baseline exploration is partial. |
| `marketMode.iosResetCommand` | `null` | Null or operator-owned JSON argument array. Overrides strategy; udid/appId format placeholders are expanded and exit zero is trusted. Must preserve binary. |
| `artifactPrivacy.privatePermissions` | `true` | Informational setting in this baseline; helpers attempt POSIX permissions unconditionally and do not consult this value. Windows ACLs are unchanged. |
| `artifactPrivacy.notes` | see shipped JSON | Informational privacy limitations; not executable validation. |
| `artifactPrivacy.sensitiveRegions` | `{"android": [], "ios": []}` | Per-platform screenshot rectangles blacked out before storage. Empty lists mean no pixel redaction. |
| `artifactPrivacy.retentionDays` | `0` | Positive days remove old run directories based on mtime. Approved maps and active inputs are retained. |

## Nested region and input-rule fields

Both comparison.ignoreRegions and artifactPrivacy.sensitiveRegions are platform
maps to arrays of rectangle dictionaries. The former only affects measurement;
the latter overwrites stored screenshot pixels before artifacts/report copies.

| Region field | Meaning |
| --- | --- |
| `x` | Left coordinate: normalized fraction or pixels according to normalized. |
| `y` | Top coordinate: normalized fraction or pixels. |
| `width` | Region width in normalized fractions or pixels. |
| `height` | Region height in normalized fractions or pixels. |
| `normalized` | True uses image dimensions for fractions; false/absent uses pixel coordinates. |

Default comparison rectangles mask the upper 3.5% of Android and 5.5% of iOS
screens. These are comparison noise policies, not privacy guarantees. Sensitive
regions default empty; configure them using known test UI geometry.

Each `autoInputRules` item uses `pattern` (case-insensitive regex) and `env`
(variable name) or `value` (inline fallback). The first match on the field label
or resource ID's final segment wins. Use `"secure": true` for any credential rule.
Password and PIN rules already require a verified native secure field.
Missing values, ambiguous fields, and failed input operations leave blockers.

## Design comparison options

Design comparison uses the selected installed app, the local procedure or
approved route, and PNG references. Workbook and manifest mappings specify the
checkpoints to compare. Folder selection also supports matching filenames to
checkpoint IDs. These per-test choices do not add any keys to
`config/local-config.json`.

| Input | Meaning |
| --- | --- |
| Excel **Figma PNG** (column G) | Optional local filename or path on a `checkpoint` row. Relative paths are resolved beside the workbook. |
| `--design-manifest` | Local JSON containing the approved revision and the `scenario`, `checkpoint`, `frame`, and `png` for each selected screen. If supplied, its mappings define the reference images. |
| `--design-folder` | Local directory containing 1–50 PNGs directly in it. With a procedure, each filename stem matches a unique app checkpoint ID case-insensitively. If a manifest or Excel **Figma PNG** mappings are supplied, use them to map every PNG in the folder. |
| Manifest `screenshotSize` and `crop` | Expected full screenshot dimensions and the viewport rectangle to compare, in pixels. The PNG must match the crop size exactly. |
| Manifest `ignoreRegions` | Rectangles in cropped viewport coordinates. For a single PNG, the dashboard exposes top and bottom strips. Design ignore regions may cover at most 25% of the viewport when measured. |
| Manifest `maxChangedRatio` | Per-frame limit for pixels above the difference threshold. The default is `0.005` (0.5%). The single-PNG workflow exposes the equivalent percentage field. |
| `--viewport match` / `--density DPI` | Temporarily match the expected full screenshot size on the selected Android device. Density is optional and defaults to the device setting. Available for local Android procedure and named-route runs. |
| `--current-screen` | Capture the verified foreground screen of the installed app at the current viewport. Use with `--screen-name`, `--reference-png`, and `--design-revision`. |
| `--approved-map` / `--screen-name` | Select a canonical checkpoint by unique title or ID from an approved map for this app and platform. |
| `comparison.ocrLanguages` | Optional local Tesseract languages for Figma text classification. Defaults to `eng`. Use `eng+jpn` when both language packs are installed, or an empty string to disable OCR. If Tesseract is unavailable, color, position, and content cues still use the screenshots. |

Design mode uses `comparison.pixelThreshold` and
`comparison.visualBlurRadius` for image measurement. Its frame-specific
ignore regions and changed-pixel limits apply in place of the global OS
comparison ignore regions and scoring thresholds. The configured
`artifactPrivacy.sensitiveRegions` still applies to app screenshots before
storage. [Figma procedure](USAGE_PROCEDURE.md#compare-an-installed-app-with-figma)

For example, use this geometry when a 720 × 1232 PNG excludes 24 pixels
from both ends of a 720 × 1280 capture. The rectangle uses screenshot pixels,
with exclusive right and bottom edges.

```mermaid
flowchart LR
    Capture["Full capture 720 × 1280"] --> Crop["Keep rows 24 through 1255"]
    Crop --> Compare["Compare with the 720 × 1232 PNG"]
```

```json
{
  "screenshotSize": [720, 1280],
  "crop": [0, 24, 720, 1256]
}
```

## Reset policy

| Strategy | Current behavior | Intended allowed use |
| --- | --- | --- |
| android_clear_data | Serial-specific pm clear, then activate | Android target data/permission isolation; binary unchanged |
| ios_simulator_reinstall | simctl uninstall/install supplied .app | Virtual iOS only; never physical market binaries |
| reset_command | Argument-array subprocess; zero exit treated deterministic | Explicit safe operator hook preserving market binary |
| relaunch | Terminate and activate the process | Real iOS fallback with partial automatic coverage |
| driver | Reuse the driver session | Compatibility path with partial automatic coverage |

Normal market runtime prevents binary supply; helpers still need explicit mode
authorization. Android clear does not reset external hardware/server state.
Real-iOS command placeholders `{udid}` and `{appId}` are expanded with str.format;
there is no shell evaluation or bundled reset tool. See REAL_DEVICE_MARKET_MODE.md.

## Evidence and privacy

Primary provenance IDs are masked and hashed. Configured sensitive values are
redacted from parsed hierarchy, checkpoint metadata, and traces. Screenshot
redaction uses `artifactPrivacy.sensitiveRegions`. POSIX permissions are
best effort, and Windows inherits local filesystem permissions. Use dedicated
non-personal test data.

See ARTIFACTS.md for output fields, SCENARIOS.md for scenario data, and
BASELINE_ASSESSMENT.md for actual validation results and unfinished fixes.
