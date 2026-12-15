# Architecture and ownership — v0.5.0

## Entry points and execution

```mermaid
flowchart LR
    Dashboard["Local dashboard"] --> Validation["Validate inputs and target"]
    Validation --> CLI["CLI subprocess"]
    Shell["CLI wrapper"] --> CLI
    CLI --> Lock["Acquire checkout run lock"]
    Lock --> Runner["Prepare target and run Appium"]
    Runner --> Evidence["Write local captures and execution evidence"]
    Evidence --> Compare["Evaluate validity and differences"]
    Compare --> Reports["HTML, PDF and JSON"]
    Reports --> Dashboard
```

The dashboard binds to loopback, validates the host and origin, and requires a
per-server token for state-changing requests. Its worker streams CLI progress
and any mapping input request. Completed results are read from local artifacts.
The dashboard is one entry point for the same CLI commands. Use
[prerequisites](PREREQUISITES.md) for host and device preparation.

## Market-mode flow

```text
CLI + config
  -> start/reuse Appium
  -> inspect baseline and candidate physical devices
  -> validate app version/build, origin, OS identity, model/environment policy
  -> persist masked provenance
  -> if gate invalid: write INVALID report; exit 3
  -> reset + launch + baseline BFS discovery
  -> recheck the baseline app and OS identities
  -> replay baseline paths on candidate, preserving checkpoint names
  -> recheck the candidate app and OS identities
  -> compare screenshots, hierarchy, execution, assertions, action timing
  -> combine comparison with coverage/provenance; write HTML/JSON
  -> stop owned Appium process; translate status to exit code
```

Virtual modes provision baseline then candidate emulators/simulators using
`devices`; scenario mode invokes `runner`, automatic mode invokes `crawler`.
Market mode uses `market` probes instead and omits the Appium app capability.

`compare-installed` uses one Appium session bound to an explicit device ID.
It checks both app IDs for installation, runs the shared scenario set on each
in sequence, and writes the same checkpoint artifacts with an app comparison
report. The scenario runner relaunches each target while preserving app data.

## Resource ownership

| Resource | Owner | Cleanup |
| --- | --- | --- |
| Existing Appium server | External operator | Tool does not stop it |
| Locally started Appium process/log | CLI start/stop helpers | Command-level finally calls stop; startup-failure cleanup needs hardening |
| Virtual emulator process/simulator | `devices` handle and CLI phase | Stop in phase finally. Preparation errors attempt cleanup of devices started by the tool. |
| Scenario Appium session | `run_scenario` | Best-effort quit in finally |
| Shared preinstalled-app session | Scripted installed-app runner | Quit after captures and report cleanup errors alongside the available evidence |
| Discovery/replay Appium session | Crawl/replay phase | Reuse per phase; close/recreate after replay failure; close at phase exit |
| Run lock | CLI `main` | Non-blocking OS file lock for comparison commands, released when its descriptor closes |
| Android design viewport | `design.android_viewport` | Saves prior size and density overrides, applies requested settings to the selected device, restores and verifies them in `finally` |
| Artifacts | Local run directory | Optional retention preserves approved maps and current inputs |

`replay_path` leaves a supplied session to its caller on error; sessions it
creates are closed on replay error and transferred on success. The traversal
records per-path session, source, and capture errors and publishes partial evidence.

## Reset and foreground boundaries

Before each queued path, terminate the target, execute its reset strategy, activate
it, settle, and verify the app is in the foreground. Android data clear uses the
explicit runtime serial. Real iOS relaunch returns non-deterministic reset evidence.
Simulator reinstall changes a virtual app installation and must remain unavailable
to market-installed binaries. External hooks are trusted on exit zero.

In safe mode, an external foreground or detected system overlay blocks the path.
Explicit system-UI scenarios verify the owner and expected control separately.
The legacy system-package allowances apply only to automatic unsafe mode.

## Discovery and comparison are separate

In automatic OS discovery, baseline paths are explored breadth-first from reset state. First-seen UI/context
fingerprints retain one representative path. Candidate replay captures artifacts
under the baseline checkpoint IDs. A matching fingerprint or a unique set of
native screen markers verifies the destination before it counts as reproduced.

Comparison joins artifacts by scenario/checkpoint and assigns the maximum applicable
risk score. INVALID is evidence validity; FAIL/REVIEW are scored differences. Report
precedence is INVALID > FAIL > REVIEW > PASS. The CLI uses invalid/high-risk counts
for its exit decision. See [artifact fields](ARTIFACTS.md).

## Baseline screen mapping and approved routes

`screen_map.crawl` maps an installed or virtual baseline by replaying paths from
launch. It prioritizes eligible native taps, tracks distinct screen states, and
records blockers and unexplored controls. For a dashboard mapping job, an OS
prompt or app decision can pause traversal for operator input. The CLI emits a
prompt on the job stream, the dashboard returns the operator's decision through
the subprocess input, and mapping rechecks the device before resuming.
Skipped branches remain incomplete. Approval binds a digest to the reviewed
scenario.

```mermaid
sequenceDiagram
    actor Operator
    participant Dashboard
    participant Mapper
    participant Device
    Dashboard->>Mapper: Start a baseline map
    Mapper->>Device: Read the foreground state
    Device-->>Mapper: Permission prompt is visible
    Mapper-->>Dashboard: Request an operator decision
    Dashboard-->>Operator: Show the prompt and route
    Operator->>Device: Make the intended choice
    Operator->>Dashboard: Continue mapping
    Dashboard->>Mapper: Send the decision to the running job
    Mapper->>Device: Recheck the screen or replay the route
```
The saved route can be replayed with source and arrival checks. Excel export can
add checkpoint assertions while preserving the original approved navigation.

`live_screen_map.OpenScreenMap` attaches to the foreground app with lifecycle
changes disabled. It verifies a return before exploring another route and
preserves an observation-only map if it cannot return. The saved result has
`mappingMode: "keep_open"`, `replayVerified: false`, and no replay steps.
[User procedure](SCREEN_MAPPING.md)

## Design comparison

```mermaid
flowchart TD
    Input["One installed app and local PNG references"] --> Route{"Navigation mode"}
    Route --> Procedure["Excel PNG column or JSON manifest"]
    Route --> Approved["Approved screen name and route"]
    Route --> Open["Already-open app screen"]
    Procedure --> Select["Resolve checkpoint references"]
    Approved --> Select
    Select --> Viewport["Use native viewport or group by requested Android size"]
    Viewport --> Replay["Execute procedure or verified route"]
    Replay --> Capture["Capture target checkpoint"]
    Open --> Capture
    Capture --> Match["Verify size, normalize color, compare using masks"]
    Match --> Report["Figma frame, app screenshot, diff and report"]
```

- `scenario_file` parses the optional Excel **Figma PNG** column into references
  on checkpoint IDs. `design.procedure_references` resolves each workbook's
  references relative to that workbook or uses an explicitly supplied manifest.
  Paths resolve to local static PNGs. Only selected checkpoints are scored.
- Named capture resolves an approved map for the app and platform and replays
  only the selected canonical journey. It validates the original approval and
  verifies that the target screen was reached. An already-open capture checks
  the foreground, refuses observed decision dialogs, and checks stability
  across the screenshot without relaunching.
- Viewport matching is available to local Android procedures and named routes.
  It uses the expected full screenshot size, including when a manifest declares
  an app crop. Each distinct size has its own execution group. The device's
  existing density is used unless a specific value is provided. The run lock
  covers execution and restoration. A restoration error makes the run invalid.
- The comparison normalizes references and captures to sRGB, enforces exact
  pixel dimensions at the selected crop, and measures unmasked pixels using
  visual thresholds. It does not substitute for OS/build provenance or
  coverage checks. [Design inputs](TEST_DATA_PREPARATION.md#prepare-figma-pngs) · [Output contract](ARTIFACTS.md#figma-comparison-artifacts)

## Intended validity and current gaps

Sign-off requires an unchanged matched app build, verified OS difference, valid
baseline evidence, deterministic branched reset on both devices, valid artifacts,
no unexplored/blocked/failed coverage, and no High/Critical regression.

The validity gates cover blocked inputs on both devices, candidate reset evidence,
replay failures, exhausted limits, unreadable summaries, missing checkpoints, and
unverified market identity after capture. Arbitrary custom UI and real-device
behavior still need separate acceptance evidence.

## Privacy

Artifacts remain local; HTML embeds paths to local report image copies. POSIX
directory/file permissions are best-effort 0700/0600, without Windows ACL changes.
Primary provenance device IDs are masked/hashed. Optional screenshot masks run
before storage, while comparison ignore masks affect measurement only. XML
redaction works on parsed attributes and text, and structured trace redaction
removes configured sensitive values before storage.
