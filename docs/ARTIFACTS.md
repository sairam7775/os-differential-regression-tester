# Artifact data contracts — v0.5.0

These fields describe the current dictionaries written by the code, not a formal
JSON schema. Keep extensions backward compatible or document migrations.
The guide images show a selected subset of the mini Link run. Keep raw device
identifiers, personal screenshots, and hierarchy in the private run folders.
Retention is local and disabled by default. [Mini Link test evidence](MINI_LINK_VALIDATION.md)

## Paths and mode distinctions

`runs/<local timestamp>-<random token>[-auto|-market-real]/<platform>/<role>/`
contains each target's evidence. `role` is baseline/candidate. A checkpoint is
`<scenario>/<checkpoint>/screen.png`, `source.xml`, and `state.json`.
Automatic modes use scenario `auto_crawl` and baseline-generated checkpoint names.
The candidate preserves those names so comparison can join corresponding paths.

`report/` contains HTML, `test-details.pdf`, comparison/summary JSON, and two image folders:

- `screen-captures/<platform>/<scenario>/<checkpoint>/` contains
  `baseline.png` and `candidate.png` where captured, copied byte-for-byte from
  the stored checkpoints. Configured privacy masking has already been applied.
- `screen-comparisons/<platform>/<scenario>/<checkpoint>/` contains
  `comparison.png` and `diff.png` for paired screenshots. The combined PNG shows
  the original baseline and candidate alongside a pixel map. Only the pixel map
  has numbered outlines, which locate up to six groups with the most changed pixels.
  Magenta pixels in the map show changes above the threshold. Gray marks ignored
  regions. The map uses the same alignment, masking, and blur as the pixel score. Large
  previews can be scaled to fit. A missing capture leaves any available
  screenshot in the captures folder without a paired comparison.

Automatic modes add coverage.json; market mode adds device-provenance.json.
The dashboard [screen map](SCREEN_MAPPING.md) creates a separate `-screen-map`
run folder with a draft scenario and screenshots. An approved comparison uses
the reviewed snapshot and includes its partial coverage in `coverage.json`.
Run timestamps/epochs use local time/time.time respectively, not a guaranteed UTC
identifier. Durations currently use wall clock and configured settling sleeps.

The PDF contains the run outcome, available app versions and builds, target OS
versions and SDK metadata, checkpoint findings, and the comparison PNGs.
For scripted and Figma runs, the **Input files** link on the PDF's first page
opens a list of the actual files supplied for that run. Each underlined filename
opens its embedded copy in PDF readers that support file attachments. The HTML
report also has direct downloads for the same files. The list includes selected
procedures, approved maps, a design manifest, and original Figma PNGs as applicable.
Folder batches include every selected PNG. Use **Download all inputs** or the PDF
reader's **Attachments** pane to save `test-inputs.zip`. The archive keeps relative
paths under `files/` where available.
`input-index.json` lists the archived files and their SHA-256 hashes. The report
counts unreadable inputs and files containing known run secrets as omissions.
Runtime configuration, app binaries, and device logs are outside the attachment scope.
One-sided captures are included when available. A run that aborts after its
directory is created gets an INVALID report with the known target details.
Unavailable metadata is labeled explicitly. The PDF omits raw device IDs and
applies the same artifact privacy expectations as the screenshots.

## Figma comparison artifacts

Design runs use a `-design` run folder. The report contains the normalized Figma
reference, cropped app screenshot, and combined image for each measured
checkpoint. `summary.json` records the design revision and installed target.
`comparison.json` records the frame name, PNG filename, SHA-256 of the normalized reference,
viewport, masks, changed-pixel limit, and result. The PDF embeds the combined
image. These private run folders can contain proprietary design exports.

Figma reports label numbered regions with likely change types such as color,
position, text, and image or content. `visual.differenceRegions` records each
number, label, and bounds `[left, top, right, bottom]` in comparison pixels.
The right and bottom edges are exclusive. Labels are estimates from the images
and have no effect on the pixel score or verdict. [Local OCR configuration](CONFIGURATION.md#design-comparison-options)

| Evidence | Location or interpretation |
| --- | --- |
| Execution inputs | A procedure with Excel PNGs or a manifest, a named route from an approved map, or a verified already-open capture. `runDetails.designReference.navigation` records the selection. |
| Folder run | `runDetails.designReference.folderBatch` identifies the run. The report lists a result for each PNG, including an INVALID row for any export that could not be mapped, read, or captured. |
| Captures | Design checkpoint evidence is under the platform folder. With viewport matching, a dimension folder such as `720x1280/` groups captures made under that display size. An already-open capture writes a screenshot and execution summary; it does not save a replay route. |
| Report copies | `report/screen-captures/` holds the normalized reference and app image used for comparison. `report/screen-comparisons/` holds the highlighted and combined PNGs. |
| Android viewport | `runDetails.designReference.viewports` records requested, original, and applied size/density and whether restoration was verified. |
| Result scope | A visual PASS means that the selected checkpoints were captured and scored within tolerance. Missing evidence, a size mismatch, or failed procedure execution makes a checkpoint invalid. |

## Runtime dictionaries (in memory)

| Field/group | Meaning |
| --- | --- |
| `udid`, `deviceName` | Actual selected target ID and readable name; raw IDs are needed in memory |
| `appPath` | Resolved supplied binary for virtual modes; None for market runtime |
| `appPackage/appActivity`, `bundleId` | Android launch identity or iOS bundle |
| `preinstalled`, `noReset`, `autoGrantPermissions` | Appium install/reset/permission intent |
| `resetStrategy`, optional `resetCommand/adbPath` | Branch reset operation and required tool/argument details |
| `checkpointSettleSeconds`, `sensitiveEnvNames/sensitiveRegions` | Capture settling and privacy inputs |

Normal market runtimes omit the `app` capability; do not persist full runtime
dictionaries as public evidence. See configuration/reset documentation.

## Checkpoint state.json

Scenario fields: `scenario`, `checkpoint`, `platform`, `assertions`, `recentActions`,
`windowSize`, `capturedEpoch`. Assertions contain `type`, `passed`, `message`.
Scenario recent actions contain type/status/error/duration since the prior checkpoint.

Automatic states additionally contain `crawler=true`, `stateFingerprint`, `path`,
and `metadata`. Metadata records depth/action count/input results/foreground on
baseline. Candidate metadata adds `replayedFromBaseline`,
`baselineStateFingerprint`, and `destinationVerified`.
Automatic `recentActions` is the complete replay trace for the retained path.
Different trace meanings between modes are intentional and must be preserved.

Optional masks redact screenshot regions before storage. Parsed native hierarchy
XML and structured paths, assertions, traces, and errors are redacted before
writing. An explicit system checkpoint records `verifiedSystemKind` with a minimal
XML marker, so its comparison can use screenshots without storing private OS hierarchy.

## run-summary.json

This is a list of scenario records, not one summary dictionary. Scenario execution
records `scenario`, `status`, `error`, `actions`, `checkpointsExpected`,
`checkpointsCaptured`, `completedSteps`, and optional `traceback`. The final
status includes continued action failures. Checkpoint assertions are stored in
`state.json`. A failure to create an Appium session records `setupFailed`.
When checkpoint evidence is unusable, `captureFailedCheckpoint` identifies the
affected step and the report marks the comparison `INVALID`.

Automatic summaries contain one `auto_crawl` entry with platform/status/error,
an empty actions list, and a `crawler` count/coverage object. Baseline status means
at least one screen was discovered. Candidate status currently means the baseline
had screens. `checkpointFailures` carries the error and trace for candidate
failures and identifies navigation failures and unavailable evidence. A confirmed
navigation failure can produce a FAIL row while incomplete coverage makes the
run INVALID. The comparator invalidates unreadable and inconsistent summaries
and reconciles the declared checkpoints with available artifacts.

## Discovery graph and candidate replay

`auto-crawl-graph.json` contains:

| Fields | Meaning |
| --- | --- |
| `platform`, `mode` | Platform and `auto_crawl` identifier |
| `screens` | First-seen checkpoint, fingerprint, hashed native markers, depth, path, and action counts/labels |
| `edges` | Queued `from` checkpoint, action, child depth; no reliable destination yet |
| `blockedActions`, `blockedInputs` | Discovered checkpoint blocker records with label/reason |
| `replayFailures` | Baseline failed paths with error and replay trace |
| `limits` | Max screens/depth/attempted paths |
| `limitReached`, `depthFrontierReached`, `queueRemaining` | Remaining/frontier indicators |
| `actionsTruncated`, `attemptedPaths`, `discoveredScreens`, `baselineReplayFailures` | Counts; paths include duplicates and failures |
| `deterministicReset`, `resetIsolationStatus` | Aggregate baseline reset evidence |
| `coverageStatus`, `coverageNote` | COMPLETE_WITHIN_POLICY/PARTIAL plus scope statement |

Actions contain `kind` (tap/scroll_down) and `label`. A tap also has `locators`,
`ordinal`, `bounds` (x/y/width/height), and `controlIdentity`, a digest of native
element attributes. Safe-mode replay checks the live element against the digest.
Persisted input labels, paths, and errors are redacted using configured values.

Trace entries contain `index`, `action`, `status`, `durationSeconds`, `inputsFilled`,
`blockedInputs`, and an error when failed. The trace can be incomplete on failure.

`auto-crawl-replay.json` contains platform/mode, `baselineScreens`,
`reproducedScreens`, `failedPaths`, `deterministicReset`, and `blockedInputs`.
Input blockers include the checkpoint and, for intermediate actions, the step
index. Failed paths store checkpoint/error/path/trace. The reproduced count
includes only captured checkpoints with verified destinations.

## Coverage and provenance

coverage.json maps each platform to coverage counts and status. `blockedInputs`
counts baseline input blockers. `candidateBlockedInputs` counts candidate blockers
at checkpoints and during replay. `baselineResetIsolationStatus` and
`candidateResetIsolationStatus` feed `resetIsolationStatus`. Complete coverage
requires both reset statuses to be deterministic and all baseline captures to be
reproduced without blockers or replay failures. The blocked-action count also
includes truncation and hierarchy parse failures.

device-provenance.json contains mode=`real-device-market-build`,
toolInstalledApp=false, baseline/candidate device facts, and validation.
Facts include platform, physicalDevice, manufacturer/model/modelVerified/name,
OS release/API/patch/fingerprint, environment/screen size, app ID/version/build,
launch activity (Android), installer/allowed installers, origin verification/method,
and toolInstalledApp. The primary deviceId is replaced by deviceIdMasked and
deviceIdSha256; marketOriginRaw is removed. Other metadata is not a complete
privacy boundary.

Validation contains valid/errors/warnings, sameHardwareModel,
sameAppVersionAndBuild, environmentDifferences, baselineOsIdentity,
candidateOsIdentity, and postCaptureIdentity for targets rechecked after capture.
The latter records the observed app version and build and whether verification
succeeded. OS tuples are JSON arrays with empty strings for unavailable components.

## Comparison, scoring, and final summary

```mermaid
flowchart TD
    Evidence{"Any invalid evidence or required coverage gap?"}
    Evidence -->|Yes| Invalid["INVALID"]
    Evidence -->|No| FailGate{"Any failure-level difference?"}
    FailGate -->|Yes| Fail["FAIL"]
    FailGate -->|No| ReviewGate{"Any review-level finding?"}
    ReviewGate -->|Yes| Review["REVIEW"]
    ReviewGate -->|No| Pass["PASS"]
```

For example, the mini Link Settings capture had the expected dimensions and 8.13% changed
pixels fails a checkpoint with a 0.5% limit. If the captured screenshot has
the wrong dimensions, that checkpoint is `INVALID` and has no eligible visual score.

comparison.json is a list of checkpoint and synthetic execution/provenance rows.
Common fields: platform/scenario/checkpoint, comparisonStatus, riskScore/severity,
reasons, behaviorRegressions, hierarchyChangeRatio, visual, and normally
missingBaseline/missingCandidate. Some synthetic provenance rows omit missing flags.
Compared pairs add hierarchyValid and relative `images.baseline`,
`images.candidate`, `images.diff`, and `images.comparison` paths. Unpaired rows
can link available captures. Consumers should resolve image paths relative to
the report directory using these fields. Older reports used `assets/`.
An unreadable capture is excluded while usable captures remain linked in the HTML
and PDF. A session cleanup error is recorded as a separate invalid execution row.

visual contains changedPixelRatio, meanDifference, dimensionChanged,
baselineSize, candidateSize. The difference image uses the same changed-pixel
mask as the metric. Hierarchy differences use multiset signatures and can also
report semantic text or state changes. Behavior includes
assertion_regression, action_failure, duration_regression, and evidence errors.

Score is the maximum matching risk, not a sum. Critical >=90, High >=70,
Medium >=40, Low <40; scores >=70 yield FAIL, >=40 yield REVIEW. Hierarchy parse
invalidity yields INVALID regardless of score. Numeric thresholds are policy,
not validated statistical confidence.

summary.json contains overallStatus, checkpoints, totalCheckpoints, highRisk, review, invalid,
checkpointInvalid, coverageInvalid, provenanceInvalid, report, and `pdfReport`.
CLI reports also include `runDetails` with the mode and known target facts.
`invalid` sums
invalid rows and aggregate flags; it is not a count of unique root causes.
`checkpoints` counts valid non-synthetic rows. `totalCheckpoints` also includes
invalid checkpoint rows. Skipped platforms are recorded in `runDetails`.
highRisk excludes INVALID rows. Overall precedence is INVALID > FAIL > REVIEW > PASS.
An empty result list produces INVALID.

For `compare-installed`, `summary.json` also contains `installedApps` with
mode, platform, shared OS version when available, both app IDs, and the
relaunch policy. This scope identifies two installed apps tested on one
device. The report compares their matching scripted checkpoints.

CLI exits use invalid/highRisk counts (0/2/3), exceptions use 1, cancellation 130.
Auto-run additionally checks partial coverage. A report or exit zero alone does
not repair the known evidence gaps or prove actual physical-device validation.
