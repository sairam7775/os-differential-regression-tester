# Automatic discovery and replay

This guide covers automatic OS comparisons. For the dashboard's reviewable
screen map, keep-open mode, and approved Figma routes, see
[Screen mapping and approval](SCREEN_MAPPING.md). Prepare equivalent target
data and the reset strategy before an automatic run. [Test preparation](TEST_DATA_PREPARATION.md)

Both `auto-run` and `market-run` use `osdiff.crawler`. Policy and limits are
documented in [configuration](CONFIGURATION.md); persisted graph/trace fields
are documented in [artifacts](ARTIFACTS.md).

## Actual algorithm

```mermaid
flowchart TD
    Reset["Reset baseline state"] --> Replay["Replay a queued path"]
    Replay --> Capture["Capture and identify the UI state"]
    Capture --> More{"More eligible paths within limits?"}
    More -->|Yes| Reset
    More -->|No| Candidate["Replay retained paths on the candidate"]
    Candidate --> Destination["Verify each candidate destination"]
    Destination --> Coverage["Record reset and coverage evidence"]
    Coverage --> Report["Compare paired checkpoints"]
```

For example, if the baseline reaches Settings but candidate replay fails before
the Settings capture, the path remains incomplete. A matching Home screenshot
cannot make automatic coverage complete.

1. Start a reusable target-specific Appium session.
2. Pop a baseline action path from a breadth-first queue, initially the empty path.
3. Terminate/reset/activate the target, then replay the path from launch.
4. Verify foreground, fill eligible inputs, and recheck foreground around each action.
5. Fill eligible inputs on arrival, then fingerprint the resulting hierarchy and context.
6. For a first-seen state, discover and filter actions, apply limits, and save a checkpoint.
7. Queue child paths unless depth/other limits stop exploration.
8. Persist graph/summary, then replay one retained path per baseline screen on candidate.

One driver is reused per phase. Session creation, replay, and capture errors
are recorded per path. The tool recreates the session for remaining paths as needed.

## State and action identity

Fingerprinting uses configured hierarchy attributes, normalized dynamic patterns,
and stable foreground context. It includes text and value by default and excludes
iOS process IDs. The fingerprint and capture use the hierarchy after input filling.

Tap actions record a label, locator candidates, ordinal, bounds, and a digest of
native element attributes. In safe mode, replay requires a unique match for the
recorded identity and checks that the live element is enabled, visible, and
allowed by the deny policy. Unverified controls fail the path. A click error
ends the action. Ordinal and coordinate targeting are available in unsafe mode.

The graph retains first-seen paths and queued `from` edges; it does not reliably
record edge destinations or duplicate-state outcomes. Candidate `reproducedScreens`
counts captures whose fingerprint or distinctive native markers verify the destination.
An unverified destination can still provide a diagnostic image.

## Policy and incomplete coverage

Deny patterns win over allowed words. Blocked controls, unresolved inputs during
either phase, action truncation, replay failures, unverified destinations,
missing captures, exhausted limits, and unverified resets yield `PARTIAL`.
Partial coverage yields `INVALID` and exit code `3`.

## Supported surface and limitations

Native control heuristics cover taps, fields, tabs/cells/buttons by type, and a
whole-window downward swipe when scrollable content is recognized. There is no
automatic back action, container-specific upward/horizontal traversal, scroll-end
proof, or full custom/WebView interaction support. Detectable unsupported
containers and unknown scroll directions leave blockers. Safe mode stops at
external apps and system overlays. Use explicit system-UI scenarios for verified
permission, camera, file-picker, and photo-picker interactions.

Printing, reprinting, Bluetooth pairing/connections, firmware, purchases, and
destructive operations remain outside automatic safe-mode validation.
