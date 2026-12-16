# Map app screens and approve a comparison

Start the [local dashboard](USAGE_PROCEDURE.md#local-dashboard), choose Android
or iOS in **Test type**, and open **Apps and devices**. Select an installed
baseline app or choose a local APK or Simulator `.app` and its baseline OS.

1. In **Inputs**, choose **Map the baseline app** and select **Map baseline
   screens**. Mapping needs one app and one baseline. You can fill in the
   candidate afterward. The mapper opens the baseline app and follows native
   controls it can identify as navigation.
2. When the draft appears, select a screen to see its screenshot, the path from
   launch, and the controls the app exposed. Select a destination in the control
   table to see that screen. Review blocked, failed, and unexplored controls.
   Download **Draft JSON** to inspect all paths and checkpoints.
3. Choose **Continue to run**. Use **Edit apps and devices** if you still need to
   choose a candidate. Keep the mapped baseline selection. Check the summary,
   then choose **Approve scenario and run**. Readiness runs before the comparison.
   Physical OS comparisons need a matching app version and build and a verified
   OS difference.
4. Follow **Run activity**, then open the HTML or PDF under **Results**.
   Reports show the results from the approved paths and keep the map's coverage
   marked **PARTIAL**. An incomplete map cannot yield a compatibility PASS.

The dashboard holds the current review while the server is running. Each map
also saves `scenario.json` and `screens/*.png` under
`runs/<timestamp>-<token>-screen-map/mapping/`. Approval saves a separate
`approved-scenario.json` for the exact reviewed scenario. You can reuse that
approved file in a compatible comparison. An edit to its scenario content
invalidates the approval. Generated files and screenshots belong in local run
folders.

![Reviewing mini Link's NEWS screen and its observed navigation path on a Pixel 10 Pro Fold](images/dashboard-map-review.png)

This launched mini Link map recorded five states in 12 attempted paths,
including Collection, NEWS, and three walkthrough pages. The map kept
unexplored or blocked routes visible. The keep-open run started in Settings,
recorded four states, and retained the same app process. Use the launched map
for approved replay. [Mini Link test evidence](MINI_LINK_VALIDATION.md)

## Download or reuse a map in Excel

In **Inputs**, open the map review and select **Download Excel** to see the
replay steps for all captured screens and recorded successful routes. Use
**Approve for export** after reviewing the map if you want to prepare the
workbook before starting a comparison. Download the approved version after
approval. Draft workbooks can be reviewed in Excel and require approval before
replay.

In the approved workbook's **Extra checks** sheet, pick a checkpoint ID,
choose an assertion and locator type, and enter the control's locator. You can
add notes for reviewers. The runner applies the extra assertions at the
checkpoint on both targets, using the original reviewed navigation. Add any
new navigation steps in a separate explicit JSON or Excel scenario.

Under **Use scenario files**, select the approved workbook on its own or add
it alongside other scenarios. Use **Browse files** for local files or **Choose
from project scenarios** to search by filename and tick the scenarios you need.
The arrows change the execution order. **Remove** and **Clear all** only change
the selection. **Paste file paths** accepts one path per line.

## Reuse a named screen in Figma comparison

```mermaid
flowchart LR
    Map["Map from launch"] --> Review["Review the Settings route"]
    Review --> Approve["Approve for export"]
    Approve --> Name["Select Settings in Figma mode"]
    Name --> PNG["Pair the reference PNG and run"]
```

1. Create a regular map from launch for the app and platform you plan to test.
   Review the route and use **Approve for export**.
2. Switch to **App against Figma** and select that installed app.
   In **Inputs**, choose **Choose a screen from an approved map** and select
   **Find approved screens**.
3. Select the screen name and route, then enter the PNG path and design
   revision. The tool replays the approved path and verifies the target.

If the map missed the screen, write a [JSON or Excel procedure](SCENARIOS.md)
that opens it, or prepare the page by hand and use **Capture the screen already
open**. For a printer-specific screen, confirm the intended model/profile
and whether it survives relaunch. [Test data preparation](TEST_DATA_PREPARATION.md)

## Keep the baseline app open

For an installed baseline, open the app on the device before starting. In
**Inputs → Map the baseline app**, the dashboard selects **Keep the baseline
app open during mapping** by default. The mapper starts at the current screen and checks each return using
an available Back or Close control, or the opposite swipe in the same pager.
If it cannot verify the previous screen, return there on the device when prompted.
If the return remains unverified, the mapper saves the screens already observed.
To skip an in-app decision, dismiss the prompt and return to the previous screen
on the device before choosing **Skip this route**. Mapping resumes after it
verifies that screen. The skipped route remains a coverage gap.

Keep-open maps and their Excel exports are for review. Clear the option and
map again when you need a scenario with verified routes from launch. For the
CLI, pass `--keep-open` with `map-screens --device`.

Open **Review screen map → Navigation history** to follow the recorded actions
in order. Select a destination to inspect its screenshot and controls. The Excel
export also includes a **Navigation history** sheet when actions were recorded. When a
return jumps over a menu, the mapper can follow the previously observed path
back to that menu to check other rows. It verifies each screen before continuing.
Keep-open mapping skips repeated ancestor taps and records them as unexplored.

### Android instax navigation

The bundled configuration identifies mini Link's Settings, News, Help, Photo
Booth, Click to Collage and Match Test controls. The available controls depend
on the printer profile and app version. On the Link 3 profile, opening **FAQ**
expands a section. Its second **FAQ** link launches a browser, so the map marks
that route as external. The mini Evo configuration recognizes the announcement
dismiss button, Settings, News, region settings, licenses, terms, privacy policy
and transferred images. It skips the external User manual link.
Other packages use general native discovery.

In `config/local-config.json`, `crawler.screenMapExternalRoutes` maps package IDs
to lists of trailing control labels. For example, `[["FAQ", "FAQ"]]` excludes
the second tap on that route. The rule applies when discovering new states in
either mapping mode. Existing approved scenario files retain their recorded paths.

## What the map can find

The mapper follows native Android and iOS accessibility hierarchies across apps.
It works from the launch state available on the selected baseline. It records
distinct observed UI states, captures a screenshot of each, and records where
each attempted control leads. Dialogs and scroll positions can produce separate
states. A control can lead back to an existing state or leave the state unchanged.
The same page can have multiple states when its visible controls change.
The mapper tries newly exposed navigation first, with Settings and menus
leading other controls on the same screen. It then checks vertical scrolling,
Help and walkthrough buttons, horizontal swipes, repeated controls from earlier
screens on the path, and return buttons. Launch-based mapping applies this
order across pending routes. For example, it can scroll a Settings list to
find more rows before spending a limited path budget on Home or Back.
Keep-open mapping uses the order within each screen and resumes the parent's
remaining routes when a tab or collapsing section returns to that screen.

On Android, a clickable row can have its visible label on a child. For example,
mini Link exposes **Appearance** as text inside a clickable Settings row. The
mapper can use that label to locate and verify the parent. It can open a
**Light mode / Dark mode** row while leaving radio selections to the user.
It records ambiguous
matches and excluded actions as blocked. The review summary counts controls per
screen state, so a persistent button can appear on multiple screens.
The generated scenario checks paths to newly discovered states and the alternate
routes it successfully observed.

The mapper relaunches between paths while preserving app data and permissions.
Run activity lists each path from launch, so repeated visits to earlier screens
are visible alongside the navigation being checked.
It waits up to 20 seconds by default for the startup screen to clear and native
controls to appear. A startup timeout blocks that path. If the first launch times
out, the dashboard reports the reason and disables approval.
On Android, keep the baseline device unlocked and its screen awake during mapping.
If the dashboard detects a permission prompt, a visible native alert, a locked
Android device, or the baseline app losing foreground, mapping pauses and opens
**User operation required**. The dialog shows the route and what to do on the
device. Use **Test sound** before mapping to check the local two-note chime.
The dashboard plays it once per new prompt. You can turn it off in the mapping
settings or in the dialog. The browser remembers your preference when local
storage is available.

| Action | What happens |
| --- | --- |
| **Continue mapping** | Handle the prompt on the phone first. Keep-open mode checks the screen again and allows up to three responses for the same pending choice during that check. Launch-based mapping retries the route once from launch. |
| **Skip this route** | When available, leave the route incomplete and move on. In keep-open mode, return to the previous screen on the phone first. |
| **Stop mapping** | End the session and keep captured screens for review. The dashboard shows **Stopped**. |

If mapping cannot recover, **Mapping stopped** shows the reason. Close the
message to inspect the activity log and any saved draft. If the dashboard
connection drops during a prompt, wait for it to reconnect before responding.

The same dialog covers recognized region, privacy and terms consent screens,
and radio-button pages that require a choice to continue. If one onboarding
decision leads to another, complete each on the device. The mapper checks for
the next decision before relaunching and verifying the route. Radio buttons
also appear by name in the map when they are visible on ordinary screens.
It checks control identity, foreground app, and the destination screen during
replay. If a reviewed path fails, the runner records that failure and tries the
remaining paths. Readable labels and stable locators help distinguish controls.
When the selected app switches screens during navigation, the mapper retries
the hierarchy read. If a destination changes during capture, the mapper discards
the frame and can retry the capture without repeating the tap or swipe.
The map lists inputs, uncertain controls, known WebViews and custom surfaces,
and the frontier left by configured limits. It skips input entry, system
prompts, external apps, and actions such as pairing, printing, purchases, and
firmware changes.

An app can have screens that require a prepared account, particular data, a
feature flag, or hardware. Mapping cannot establish that it has found every
screen. The mapper scrolls within visible native containers. On Android it also
swipes left and right inside classic ViewPager and horizontal scroll views.
When reversing through a classic ViewPager reveals the same page content with
different controls outside it, the map records the newly observed state. It
checks new navigation controls and labels a swipe as unexplored if it already
tested that page content and direction along the same route into the pager.
Other horizontal gestures, custom views, and WebViews may need explicit scenarios.
Use a prepared test device and review these gaps against your expected screen list.

## App-specific navigation controls

Set `crawler.screenMapNavigation` in a trusted local config for additional
controls you have confirmed only navigate. Entries are grouped by the baseline
package or bundle ID. Use a stable accessibility ID or Android resource ID.
`${APP_ID}` substitutes the target package when the scenario replays.

```json
{
  "crawler": {
    "screenMapNavigation": {
      "com.fujifilm.instaxminiLink": [
        {"strategy": "id", "value": "${APP_ID}:id/settingsButton", "label": "Settings"}
      ]
    }
  }
}
```

Deny rules still apply. App-specific controls must be unique, enabled, displayed,
and inside the target app. Existing crawler screen, depth, action, and path limits
also apply. See [configuration](CONFIGURATION.md) for these settings.

An entry can include a `label` for the review screen and a `pager` resource ID
to require that Android ViewPager to be visible. Use `crawler.screenMapPagerButtons`
to associate the arrows of a known pager with its swipe directions. The mapper
tries the native buttons first and uses an equivalent swipe when a button is
unavailable or fails to reach another state.

The mini Link+ Home layout exposed `settingsButton` in the measured run.
The example above shows the entry used in the local config. The shipped mini
Link config includes both Settings controls, the walkthrough's Skip and arrow
buttons, open-source licenses, terms of use, INSTAX AiR Studio, Click to Collage,
and Match Test. Complete the app's permission setup on the test device before
mapping beyond those prompts. The mapper records the prompt if it appears.
