# Prepare test data and design references

Prepare a repeatable starting state before writing a scenario or exporting a
Figma frame. Differences in account data, printer model, locale, or app settings
can change a screen even when the layout is correct.

## Record the starting state

| Record | Example |
| --- | --- |
| App identity | App name, package or bundle ID, marketing version, and build. For an OS differential, record the same installed store build on both devices. For app variants, record both IDs and builds. |
| Device and viewport | Model, OS release/build or patch, orientation, fold state, screenshot width and height, and Android density when it matters. |
| Display and locale | Language, region, theme, font size, display size, and keyboard if a journey uses it. |
| App state | Signed-in test account, onboarding completion, selected app mode or printer model, permission choices, and whether the test starts from launch or a manually prepared page. |
| Content | A known gallery size and sort order, synthetic photos, known test files, or a seeded test account. Use the same logical content on comparable targets. |
| Network and accessories | Backend or offline state and any accessory condition that affects the UI. A connected-printer screen and a disconnected-printer screen need different references. |
| Expected outcome | The target screen or state, its visible verification control, checkpoint ID, and reference revision where applicable. |

Keep these details in a private test record. Use disposable test accounts, stock
or synthetic images, plain test files, and non-personal data. Put secrets in the
launching process environment and keep device IDs and artifacts out of Git.
The tool does not load a `.env` file. [Configuration and privacy](CONFIGURATION.md#evidence-and-privacy)

## Seed and restore comparable states

- Open the selected app on each target and complete the same intended setup.
  Set the theme, region, and account to the same starting state when the test
  depends on them. For permission coverage, describe the exact starting
  permission and the response to test.
- Prepare identical gallery or file-picker content. For Mini Link, use a small
  set of known sample photos with an agreed order and count. Keep the Figma
  design's sample content consistent, or document the expected difference in
  the run record.
- For a screen that requires Mini Link+ or another printer profile, select the
  intended profile on the dedicated device. Verify whether the selection
  survives an app relaunch. If reaching the exact state requires manual
  preparation, open it yourself and use **Capture the screen already open**.
  Automatic safe-mode crawling excludes Bluetooth connections, pairing,
  printing, firmware, purchases, and destructive actions.
- Scripted installed-app procedures relaunch each app and preserve its data.
  A scenario action can still change a saved preference, create content, or
  trigger a backend operation. Restore changed preferences after the final
  capture or before the next run. For a dual-target test, prepare equivalent
  data on both targets independently.
- Automatic Android market discovery can clear app data and permissions between
  paths. Use a dedicated device and a repeatable seed. Automatic iOS relaunch
  preserves app data, so default relaunch-only coverage stays partial. Check
  the [reset model](REAL_DEVICE_MARKET_MODE.md#reset-strategy) before selecting
  automatic coverage.

## Match the procedure to the expected screen

```mermaid
flowchart LR
    State["Agree on theme, content, and app mode"] --> Route["Prepare the route or open the page"]
    Route --> Check["Verify the expected state"]
    Check --> Capture["Capture the checkpoint"]
    Capture --> Restore["Restore changed preferences"]
```

1. Give the scenario a stable name, such as `mini_link_figma`, and each
   capture a unique checkpoint ID, such as `settings`.
2. Write one action per Excel row or JSON step. Verify each locator on the
   selected installed build and locale. Prefer a stable resource ID or
   accessibility ID. Use an XPath based on the actual native hierarchy when
   a stable ID is unavailable.
3. At each checkpoint, check a distinctive control, state, or title. If the
   scenario selects a radio button, verify that the selected control is checked
   when it is visible. If selecting it closes a dialog, reopen the dialog to
   verify the selection, or capture the resulting page if that is the intended
   comparison.
4. Use a separate reference if light and dark themes, orientations, or app
   states are both in scope. Verify the app is showing the same state at
   capture time.

In the measured mini Link workflow, the procedure verified the Settings icon
on Home, opened Settings, and verified the OSS button before capturing.
The installed app showed English labels, version 7.1.1, and a disconnected
printer. The reference showed Japanese labels, version 5.4.0, and a
connected-printer indicator. Record those differences before interpreting
an image result. [Excel and JSON scenario formats](SCENARIOS.md)

## Prepare Figma PNGs

```mermaid
flowchart LR
    Frame["Figma frame 360 × 640 logical units"]
    Export["PNG export 720 × 1280 pixels"]
    Device["Android capture 720 × 1280 at 320 dpi"]
    Frame -->|Export at 2×| Export
    Export -->|Match the viewport| Device
```

1. Confirm the approved frame and revision with the design owner. Match the
   intended platform, app variant, screen state, theme, and data. A frame
   featuring a different app version can still provide a visual reference,
   but record the version difference when interpreting results.
2. Export an opaque PNG with the intended background. Record the frame size
   and export scale. A 360 × 640 logical frame exported at 2× is 720 × 1280 px.
   Use sRGB where practical. The tool converts PNGs with embedded profiles
   to sRGB for comparison. [Figma export settings](https://help.figma.com/hc/en-us/articles/13402894554519-Export-formats-and-settings-for-static-designs)
3. Match the capture viewport to the PNG. For a local Android procedure or an
   approved route, enable **Match the Android viewport to the Figma reference**.
   Supply a density only if you know the reference's logical scale. For the
   360 × 640 at 2× example, 320 dpi gives that logical size. The tool restores
   the prior Android overrides after capture and records whether restoration
   was verified. An already-open screen uses the current viewport.
4. Use a manifest if the PNG represents a crop within a larger screenshot or
   each checkpoint needs its own pixel tolerance or masks. Use narrow masks
   for expected dynamic regions such as an OS clock. Keep any control or
   layout under test visible in the comparison.

### Excel reference example

```text
mini-link-validation/
  mini_link_figma.xlsx
  references/
    home-help.png
    settings-menu.png
```

| Action | Checkpoint ID | Figma PNG (column G) |
| --- | --- | --- |
| `checkpoint` | `home` | `references/home-help.png` |
| `checkpoint` | `settings` | `references/settings-menu.png` |

Enter the locator and assertion fields as usual. An image in the workbook
folder can be referenced by filename alone. Leave **Figma PNG** blank on
actions and on checkpoints outside the visual comparison. Select the workbook
under **Run a JSON or Excel procedure** and leave the design manifest blank.
If you supply a manifest, its mappings determine the reference images.

### Which navigation option fits the data?

| Available starting state | Choose |
| --- | --- |
| You have repeatable steps and control locators | **Run a JSON or Excel procedure**. Add PNG paths in column G of Excel, or use the manifest for JSON or advanced options. |
| The app map has a verified route to the screen | **Choose a screen from an approved map**. Use **Approve for export** after reviewing the regular launch map, then select the named route in Figma comparison. |
| You reached the state by hand or it depends on a transient choice | **Capture the screen already open**. Name the page, keep it in the foreground, and use a matching viewport reference. |
| Mapping paused on a permission, privacy, or onboarding choice | Make the intended decision on the device and continue. To skip a branch, follow the dashboard instruction to return to the expected screen where required. Review the resulting coverage gap. |

Before treating a Figma result as a quality gate, exercise one known-good
capture and one intentional difference. Review the images and confirm that
the tolerance catches the change you care about.

[Prerequisites](PREREQUISITES.md) · [Figma comparison procedure](USAGE_PROCEDURE.md#compare-an-installed-app-with-figma) · [Report artifacts](ARTIFACTS.md)
