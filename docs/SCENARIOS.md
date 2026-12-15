# Explicit scenario format

## Excel template

Copy the [Excel scenario template](../scenarios/examples/mini_link_settings.xlsx).
On the **Scenario** sheet, edit the name in B2 and choose a platform in B3.
Keep the headings on row 6. Starting on row 7, enter one step per row in
execution order. Choose **Action** and **Locator type** from the dropdowns,
then replace the sample control IDs with your app's IDs.

- `checkpoint` requires a unique **Checkpoint ID**. Fill in both locator columns
  to add a check that a control is displayed before capture.
- For Figma comparison, enter a PNG filename or path in **Figma PNG** (column G)
  on each checkpoint to compare. Relative paths resolve from the workbook
  folder. Leave the column blank on action rows and checkpoints that only
  capture evidence.
- `tap`, `wait_for`, and `type_text` require both locator columns. Use **Text or
  seconds** for the text to type, and optionally set a locator timeout.
- `sleep` uses **Text or seconds** for its duration. `back` needs only the action.

In the dashboard, choose **Scenario → Use scenario files** and add the workbook.
You can also pass its path to the CLI with `--scenario`. Use JSON for scenarios
that require other action types or different locators per platform.

### Example checkpoint for an appearance procedure

```mermaid
flowchart LR
    Start["Launch app"] --> Settings["Tap Settings"]
    Settings --> Appearance["Open Appearance and mode selector"]
    Appearance --> Light["Choose Light mode"]
    Light --> Capture["Verify selection and capture checkpoint"]
```

Set the workbook name in B2 to `mini_link_light_mode` and choose `android` in
B3. A procedure run launches the selected app. Add ordered `tap` rows for
Settings, Appearance, the light/dark menu, and the Light mode choice. Use
locators verified on the installed app. Close with the expected capture, for
example:

| Action | Checkpoint ID | Locator type | Locator ID or value | Figma PNG |
| --- | --- | --- | --- | --- |
| `checkpoint` | `light_mode_selected` | `xpath` | `//android.widget.RadioButton[@text='Light mode' and @checked='true']` | `designs/light_mode_selected.png` |

This example locator fits a visible Android radio button that exposes that
text and checked state. If the dialog closes after selection, reopen it for
that assertion or use a checkpoint that verifies the resulting Settings page
and matches its reference. Review and restore any saved preferences changed
by the procedure. [Test data preparation](TEST_DATA_PREPARATION.md)

The checkpoint ID links the procedure to its output. With scenario
`mini_link_light_mode`, the capture is stored under
`mini_link_light_mode/light_mode_selected/screen.png`. In an Excel Figma run,
column G on that row links the capture to `designs/light_mode_selected.png`.

## JSON scenarios

Scenario mode (`run`) uses virtual devices and operator-supplied APK/Simulator
`.app` binaries. It provides deterministic step intent, not automatic safe-mode
policy. Crawler deny rules do not apply to explicit scenarios. Review every
action and use dedicated test data; no destructive production/hardware operations.

## Root fields

| Field | Meaning |
| --- | --- |
| `name` | Scenario artifact directory and summary identity; use a unique simple name |
| `description` | Informational text; not used by the runner |
| `platforms` | Optional platform applicability, normally `android`/`ios` |
| `steps` | Ordered action/checkpoint dictionaries |

Names/checkpoint IDs become local paths; keep trusted identifiers without absolute
paths or `..`. Repeated names/IDs can overwrite artifact or summary identity.
The sample core_navigation IDs are placeholders, not INSTAX app identifiers.

The dashboard can generate a scenario from a [screen map](SCREEN_MAPPING.md).
Its `screenMap` field contains the native states, control outcomes, paths, and
coverage gaps. `mapped_relaunch` and `mapped_action` steps execute the approved
routes. A checkpoint with `mappedScreen` verifies the intended screen before
capture. The runner verifies approval of the exact generated scenario content.

## Steps and locators

| Type | Main fields | Behavior |
| --- | --- | --- |
| `tap` | `locator`, optional `timeout` | Wait for presence and click |
| `type_text` | `locator`, `text`, optional `clear`, `timeout` | Expand env variables and send keys; failed clearing is ignored |
| `wait_for` | `locator`, optional `timeout` | Wait for presence, not necessarily visibility |
| `sleep` | `seconds` | Fixed pause |
| `back` | none | Driver back action |
| `swipe` | `startX/startY/endX/endY`, `durationMs` | Window-relative coordinates |
| `terminate_app` | `appId` | Terminate specified app |
| `activate_app` | `appId` | Activate specified app |
| `checkpoint` | `id`, optional `assertions`, `settleSeconds` | Readiness assertions, settling, screenshot/hierarchy/state capture |

Use `platforms` to restrict a step to selected operating systems. For ordinary
actions, `continueOnFailure` continues to collect evidence and records a failed
scenario verdict, even when the failed action follows the last checkpoint.
Use unique scenario IDs and checkpoint IDs that are unique on each applicable
platform. IDs start with a letter or digit and can also contain dots,
underscores, and dashes.
`secure` in an explicit text-entry step is an informational hint.

Locator shapes are shared `{strategy, value}` or per-platform dictionaries:

```json
{"android": {"strategy": "accessibility_id", "value": "home_title"},
 "ios": {"strategy": "accessibility_id", "value": "home_title"}}
```

Strategies: `accessibility_id`, `id`, `xpath`, `class_name`,
`android_uiautomator`, `ios_predicate`, `ios_class_chain`. Prefer stable IDs.
Neither strategy validation nor sample locators establish that an intended
control exists on a real application; replace placeholders and test readiness.

## Assertions and capture

Assertions support `element_present`, `text_equals`, `enabled`, and `displayed`,
with `locator`, optional `timeout`, and `value` for comparisons. Text expectations
expand environment variables. Assertions return passed/message records rather
than raising; false assertions currently do not stop checkpoint capture.

```json
{"type": "checkpoint", "id": "home", "settleSeconds": 0.5,
 "assertions": [{"type": "element_present",
   "locator": {"strategy": "accessibility_id", "value": "home_title"}}]}
```

Assertions run before screenshots/source. Each checkpoint persists actions since
the previous checkpoint, window size, and capture epoch. Session startup/step
exceptions return failed scenario details and attempt quit. Baseline assertion
failures are not yet fully invalidated by the comparator; see the assessment.

## OS prompts, camera screens, and file pickers

Use an explicit JSON scenario for these steps. Open the surface through the
app's normal entry point. Declare the foreground package or bundle ID that
Appium reports and an observable marker for the intended screen. The mapper
continues to record system surfaces for review during automatic discovery.

| Step | Required evidence |
| --- | --- |
| `system_tap` | `system.kind`, `system.owner`, `system.marker`, and the `locator` of the button or test file to tap. Only one displayed, enabled target may match. |
| `system_alert` | iOS permission alert. Specify `system.kind` as `permission`, `system.owner`, exact `alertText`, exact `buttonLabel`, and `response` as `accept` or `dismiss`. Scope the step to iOS. |
| `checkpoint` with `system` | `id` and the same `system.kind`, `system.owner`, and `system.marker` used to identify the view. Records the screenshot and surface kind. OS hierarchy contents are omitted from the artifact. |
| `return_to_app` | `locator` for a control or heading on the expected app screen after the OS flow. The runner verifies foreground identity and that this marker is displayed. |

Choose `permission`, `camera`, `photo_picker`, or `file_picker` as the surface
kind. For a camera within the app, or an iOS alert whose reported active bundle
is the test app, set `owner` to `${APP_ID}`. In installed-app comparisons the
runner substitutes each target's actual app ID in locators. System steps wait
up to 10 seconds by default, with an optional `timeout` up to 60 seconds.

For example, after opening Android's document picker, use a step like this.
Replace the package and locators with values observed on your test device.

```json
{
  "type": "system_tap",
  "system": {
    "kind": "file_picker",
    "owner": "com.google.android.documentsui",
    "marker": {"strategy": "id", "value": "com.google.android.documentsui:id/dir_list"}
  },
  "locator": {"strategy": "xpath", "value": "//*[@text='osdiff-fixture.txt']"}
}
```

Place the same named synthetic file or image on both targets and verify the
imported content after returning to the app. Use dedicated test devices and
apply the project's screenshot masks when a system capture needs them. Camera
capture requires a target that supports it and a consistent test scene. A run
that cannot verify the intended surface, control, or return reports a system UI
block with an INVALID comparison result. Excel can still be used for the
standard scenario actions listed above.

## Credentials and OS-sensitive flows

Use `${TEST_USER_EMAIL}`/`${TEST_USER_PASSWORD}` environment references in trusted
scenario files; `.env` is not automatically loaded. Current assertions/errors and
raw hierarchy redaction have privacy gaps, so do not use personal credentials.
Set storage screenshot masks separately from comparison ignore masks.

Cover camera/photo/file picker, permissions, keyboards, accessibility, background/
foreground, offline recovery, and navigation with explicit checkpoints. OS-sensitive
system locators can differ; maintain meaningful assertions instead of weakening
validity. Real printer/firmware/payment flows require a separately reviewed hardware
test process and do not belong in automatic safe-mode crawling.
