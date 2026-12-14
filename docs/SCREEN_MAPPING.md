# Map app screens and approve a comparison

Start the [local dashboard](USAGE_PROCEDURE.md#local-dashboard), choose Android
or iOS in **Test type**, and open **Apps and devices**. Select an installed
baseline app or choose a local APK or Simulator `.app` and its baseline OS.

1. In **Scenario**, choose **Map the baseline app** and select **Map baseline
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

## What the map can find

The mapper follows native Android and iOS accessibility hierarchies across apps.
It works from the launch state available on the selected baseline. It records
distinct observed UI states, captures a screenshot of each, and records where
each attempted control leads. Dialogs and scroll positions can produce separate
states. A control can lead back to an existing state or leave the state unchanged.
The same page can have multiple states when its visible controls change.
The mapper checks eligible taps before queued scrolls or swipes so menus and
other button-driven paths are explored before deeper gesture paths.
The generated scenario checks paths to newly discovered states and the alternate
routes it successfully observed.

The mapper relaunches between paths while preserving app data and permissions.
Run activity lists each path from launch, so repeated visits to earlier screens
are visible alongside the navigation being checked.
It waits up to 20 seconds by default for the startup screen to clear and native
controls to appear. A startup timeout blocks that path. If the first launch times
out, the dashboard reports the reason and disables approval.
On Android, keep the baseline device unlocked and its screen awake during mapping.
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
      "com.example.app": [
        {"strategy": "id", "value": "${APP_ID}:id/catalog_tab"}
      ],
      "org.example.ios": [
        {"strategy": "accessibility_id", "value": "section-catalog"}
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

The local mini Link config includes Settings, the walkthrough's Skip and arrow
buttons, open-source licenses, terms of use, INSTAX AiR Studio, Click to Collage,
and Match Test. Complete the app's permission setup on the test device before
mapping beyond those prompts. The mapper records the prompt if it appears.
