# UI review verification, December 18, 2026

Tested on macOS with Python 3.11.14 from the project virtual environment.
The base commit was `f1c7ad99822c0828066e4d2b75ea0725a5e9f209`. Results
include local changes. They do not describe a published release.

**218 tests passed, with zero failures, errors or skips.** All 12 modules
also passed separately. The 28 focused tests in `tests/test_review_fixes.py`
use synthetic device responses. They include a crawl returning to Home and
a candidate replay that must account for both checkpoint captures.

```mermaid
flowchart LR
    A[Check target and app identity] --> B[Verify control and destination]
    B --> C[Capture every route]
    C --> D[Replay and compare]
    D --> E{Complete evidence?}
    E -->|Yes| F[Score differences]
    E -->|No| G[Block compatibility PASS]
```

## Finding register

The first column gives the severity and review number. Locations refer to
the local working tree. Python modules other than `osdiff.py` are in `osdiff/`.
The last column names the relevant test module or manual check.

| Finding | Location | Trigger and change | Check |
| --- | --- | --- | --- |
| P0-01 | crawler.py:230 | A generic row can conceal Print. Require navigation evidence, inspect descendants and recheck the live subtree before clicking. Block switches and opaque surfaces. | review_fixes, hardening |
| P0-02 | crawler.py:949 | Alternate routes to one state now receive individual captures and replay checks. Expand each state once. | review_fixes |
| P0-03 | market.py:82 | Keep full version suffixes and require an exact package and installer match. Reject missing or conflicting facts. | review_fixes, market_mode |
| P1-01 | crawler.py:789 | Failed Simulator removal stops reinstall and prevents a deterministic reset claim. | review_fixes |
| P1-02 | evidence.py:61 | A different Android product or signing tag alone cannot establish an OS difference. | review_fixes |
| P1-03 | crawler.py:293 | Include selection and visibility in state identity. Invalid geometry and unverified scroll completion block full coverage. | review_fixes, hardening |
| P1-04 | compare.py:68,476 | Empty signatures and missing checkpoint identity invalidate the comparison. | review_fixes, regressions |
| P1-05 | osdiff.py:419 | Verify virtual app metadata and SHA-256 across phases to detect replacement. | review_fixes, regressions |
| P1-06 | market.py:226 | Read nested iOS device facts and check physical-device evidence. | review_fixes, market_mode |
| P1-07 | evidence.py:71 | Check both QEMU properties and emulator serials. Reject failed or malformed probes. | review_fixes |
| P1-08 | screen_map.py:92 | Check approval, platform, baseline ID, graph paths and generated steps. Reject observation-only maps. | review_fixes, screen_map |
| P1-09 | devices.py:373,455 | Track Simulator ownership by ID. Preserve unrelated and previously booted devices. | review_fixes |
| P1-10 | design.py:361 | Journal display overrides, verify restoration and reject unexpected changes on recovery. | design, review_fixes |
| P1-11 | report_inputs.py:32 | Inspect decoded JSON, workbook XML and PNG metadata. Allow disabling original attachments. | review_fixes, design |
| P1-12 | osdiff.py:98, market.py:23 | Remove personal device names from provenance and sanitize errors and retained server logs, including startup failures. | review_fixes, dashboard |
| P2-01 | osdiff.py:114 | Require ready JSON, respect the base path and reap owned processes on timeout. | review_fixes, live server |
| P2-02 | readiness.py:56 | Diagnose specific WebDriverAgent causes separately from general connection errors. | readiness, review_fixes |
| P2-03 | osdiff.py:364 | Pass the resolved ADB executable into Android reset. | review_fixes |
| P2-04 | scenario_file.py:157 | Validate steps, locators, assertions, environment inputs and timing before a session. | scenario_file, review_fixes |
| P2-05 | osdiff.py:1287 | Reject mixed-size action sequences. Group checkpoint-only procedures by size. | design, review_fixes |
| P2-06 | design.py:461 | Check original reference digests through staging. Reload changed exports and retake affected captures. | dashboard, review_fixes |
| P2-07 | dashboard.py:717 | Require app and OS metadata and record manual scope and capture times. | dashboard, design |
| P2-08 | osdiff.py:290 | Exclude selected manual captures from retention cleanup. | hardening |
| P2-09 | compare.py:282 | Use the same included pixels for both visual metrics and comparison workflows. | review_fixes, design |
| P2-10 | crawler.py:1034 | A shared marker cannot establish a replay destination. Verify normalized state and foreground. | hardening, screen_map |
| P2-11 | crawler.py:635 | Check capture stability and retry a read without repeating the action. | hardening, screen_map |
| P2-12 | runner.py:330 | Separate transport, session, evidence and cleanup errors from candidate regressions. | installed, regressions |
| P2-13 | dashboard.py:605 | Distinguish stale restoration from active capture, gate store access and enforce prompt permissions and timeout. | dashboard, review_fixes |
| P2-14 | dashboard.py:98 | Display inventory failures separately from successful empty inventories. | readiness, Chrome |
| P2-15 | compare.py:996 | Label missing measurements as unavailable. | regressions, HTML template inspection |
| P2-16 | compare.py:402 | Treat a single timing outlier as diagnostic. Require repeated samples for median-based regression labels. | review_fixes |
| P3-01 | evidence.py:10 | Share typed identity, capture, failure and replay contracts. Larger module restructuring remains incremental. | full suite |
| P3-02 | README.md:9 | Separate historical validation and current behavior. Update setup, mapping, timing, scenario and display guidance. | documentation check |
| P3-03 | tests/browser_dashboard.py:1 | Exercise the real dashboard in Chrome with a synthetic inventory, and run modules in isolation. | Chrome, 12 modules |

## Reproduction and limits

```sh
.venv/bin/python -m unittest discover -s tests -v
for file in tests/test_*.py; do
  .venv/bin/python -m unittest discover -s tests -p "${file##*/}" || exit 1
done
.venv/bin/python tests/browser_dashboard.py
.venv/bin/python -m compileall -q osdiff.py osdiff tests
node --check dashboard/dashboard.js
git diff --check
```

The Chrome test checked inventory warnings, report attachment selection and
the Figma workflow with no devices. A separate local Appium process responded
at both the default path and `/wd/hub` in successive runs. Both processes
exited and removed their logs. Nine JSON files parsed successfully.

No mobile Appium session, physical phone, emulator or Simulator was used in
this verification. Real iPhone signing, paired OS comparisons, interrupted
display restoration on hardware, Windows setup and live app navigation still
need acceptance testing. Navigation filters can miss custom controls and
unsupported languages. Review partial coverage before drawing conclusions.
Approval digests detect changes but cannot authenticate the reviewer. Inspect
screenshots for private content before sharing reports.
