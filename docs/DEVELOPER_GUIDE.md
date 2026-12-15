# Developer guide and handoff

## What this project proves

The business question is whether an OS release/build/patch changes the behavior
of one unchanged production app build. Android/iOS and Fujifilm INSTAX companion
apps are the intended use cases. Compare equivalent test accounts/data and
environment settings; backend/hardware/content differences are confounders.

`market-run` is the production-oriented path and never supplies a target app binary.
`auto-run` and `run` are virtual-device development paths. Keep their provisioning
operations separate from physical market devices. Current results are limited by
the [baseline assessment](BASELINE_ASSESSMENT.md), not by the strength of a label
such as "hardened" or a feature flag in the informational manifest.

## Source map

| File/module | Responsibility | Main entry points |
| --- | --- | --- |
| `osdiff.py` | CLI, config, Appium process, orchestration, reports, exit codes | `main`, `market_run_cmd`, `compare_design_cmd`, `auto_run_cmd`, `run_cmd` |
| `osdiff/dashboard.py` and `dashboard/` | Local UI, target validation, job progress, approvals and report links | `build_job`, `build_mapping_job`, `Dashboard` |
| `osdiff/devices.py` | Virtual target provision/identity/cleanup | `prepare_android`, `prepare_ios`, `stop_android`, `stop_ios` |
| `osdiff/market.py` | Physical probes, provenance gate, preinstalled runtimes | `probe_*_market_device`, `validate_market_pair`, `market_runtime` |
| `osdiff/runner.py` | Shared Appium capabilities and explicit scenarios | `_options`, `run_scenario`, `run_target` |
| `osdiff/crawler.py` | Discovery, reset/replay, native actions, graph artifacts | `crawl_baseline`, `replay_candidate_graph`, `coverage_summary` |
| `osdiff/screen_map.py` | Baseline screen map, reviewed scenario, guarded replay | `crawl`, `draft_scenario`, `Playback` |
| `osdiff/live_screen_map.py` | Current-screen map with verified return paths | `OpenScreenMap` |
| `osdiff/scenario_file.py` and `osdiff/mapped_workbook.py` | Explicit JSON and Excel, Figma PNG references, reviewed-map workbook import/export | `read_scenario`, `export_workbook` |
| `osdiff/design.py` | Design reference intake, named routes, Android display ownership, image evidence | `procedure_references`, `approved_screens`, `android_viewport`, `evaluate` |
| `osdiff/compare.py` | Checkpoint/execution comparison and reporting | `compare_platform`, `write_report` |
| `osdiff/fsutil.py` | Artifact writing, POSIX permissions, masks/redaction | `write_json`, `write_text`, `mask_image_regions` |

The package `osdiff` and root script `osdiff.py` share a name intentionally:
run `python osdiff.py ...`; internal imports use the package directory.

```mermaid
flowchart LR
    Excel["Excel checkpoint and PNG path"] --> Parse["scenario_file reads references"]
    Parse --> Select["design resolves the PNG"]
    Select --> Run["runner executes the checkpoint"]
    Run --> Diff["compare measures visual differences"]
    Diff --> Report["HTML, PDF and JSON"]
```

For example, to diagnose a workbook checkpoint with a missing reference, start
with `test_scenario_file.py` for path resolution and dashboard validation.
If the reference resolves but the capture size is wrong, check the size
validation in `design.py` and the corresponding test in `test_design.py`.

## Contracts to preserve

- A runtime dictionary identifies `udid`, optional `appPath`, package/bundle,
  `preinstalled`, reset strategy, and privacy settings. Market runtimes have no
  app binary and use `preinstalled=True`, `noReset=True`.
- `replay_path` returns `(driver_or_none, trace, error_or_none, deterministic)`.
  Supplied sessions are caller-owned; a created session is closed on failure
  and transferred on success. Creation itself is outside its replay exception handler.
- `discover_actions` returns `(actions, blocked_reasons, input_fields)`. Its
  locator/ordinal representation is known to need safe live-target validation.
- `crawl_baseline` returns/persists a discovery graph. Candidate replay uses
  its screen paths and checkpoint names, then returns capture/failure/reset counts.
- `compare_platform` returns scored result rows. `write_report` combines these
  with supplied coverage/provenance and returns the summary used for CLI status.
- `compare-design` scopes a result to selected visual checkpoints. Preserve
  exact viewport checks, approval validation, and restoration verification.
  Keep the open-screen capture free of app launch or navigation actions.
- JSON contracts are dictionaries rather than typed schemas. Make compatibility
  changes explicit, including behavior of older artifact/config files.

See [configuration](CONFIGURATION.md) and [artifact contracts](ARTIFACTS.md).

## Work safely on the baseline

Read the assessment before implementing fixes. Start with safe action resolution,
redaction, and false-PASS/coverage/provenance validation.
Add a focused regression test for each confirmed bug. Avoid rewriting working
market capability construction, explicit device targeting, BFS orchestration,
existing report escaping, or version/build matching without a concrete reason.

Documentation currently marks unresolved defects directly in source docstrings.
Update those notes when a fix is implemented and verified; do not treat a comment
as a fix. Keep any functional fix in a separate logical commit from explanatory edits.

## Testing and evidence

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_market_mode.py -v
.\.venv\Scripts\python.exe -m compileall -q osdiff.py osdiff tests
```

Use `./.venv/bin/python` for the same commands on POSIX. Install `requirements.txt`
first; dependencies are not currently optional for all test/CLI paths.
The original attempt had 14 passing methods and three error entries, not a green
38-method suite. Compilation and isolated synthetic probes are separate evidence.

The tests use temporary artifacts/mocks and do not validate physical devices,
signing, real Appium transport, printer safety, or simulator runtime behavior.
The stabilized suite uses real Appium option classes and scoped mocks for driver
construction. In the earlier stabilization pass, all seven modules passed independently and the review fixes passed
79 tests in the project virtual environment with zero failures, errors, or skips.

The screen mapping change passed 90 tests in the project virtual environment
with zero failures, errors, or skips. Separate Appium checks used installed
test apps on an iOS Simulator and Android emulator. The iOS check exercised
dashboard approval, replay, and PDF output. The Android check saved the map and
screenshots and paused for review. These checks provide virtual device evidence.

The Figma viewport and navigation update passed 136 tests in the project
virtual environment with zero failures, errors, or skips. A separate Android
emulator run approved a fixture map and replayed its named Settings screen,
then ran a JSON scenario to the same screen. Both produced matching 720 × 1280
captures at 320 dpi and verified display restoration. An open-screen fixture
run preserved the existing Android process. These checks validate the fixture
workflows on an emulator.

The Claude review fixes passed **164 tests** with zero failures, errors, or skips.
All 11 test modules also passed in separate Python processes. The checks used the
project virtual environment, fixture artifacts, and mocked device calls. The CLI
also served the dashboard HTML and JavaScript on loopback in a local HTTP smoke
test. The review fixes still need live-device and Windows acceptance.

The earlier 138-test revision included an Android emulator dashboard run that
used the **Figma PNG** Excel column without
a manifest, captured at 720 × 1280, verified display restoration, and produced
HTML and PDF. Separately, a physical Pixel 10 Pro Fold capture exercised
Mini Link+ at 720 × 1280 / 320 dpi and verified restoration of the original
display settings. Its Figma result was diagnostic because gallery content and
printer state differed. Paired real-device market sign-off remains pending.

The connected-device mini Link examples used commit `8976d85` and real Appium
captures on the Pixel 10 Pro Fold. The workflow record distinguishes completed
visual captures, partial maps, and preflight or device-availability blockers.
[Mini Link test evidence](MINI_LINK_VALIDATION.md)

The documentation update verified unchanged executable ASTs in all 11 Python
files, added 135 top-level function contract docstrings, preserved runtime
configuration/scenario steps/dependency pins, parsed all four JSON data files,
checked local Markdown links, compiled Python, and parsed both PowerShell scripts.
The suite rerun still produced 14 passing methods and the same three error entries.
These checks establish an explanatory change, not fixes for the assessed defects.

For comment/docstring-only Python changes, compare parsed executable ASTs after
removing docstrings, then compile. For JSON examples, parse every file and confirm
runtime settings are unchanged. These checks complement the existing suite; they
do not establish full runtime safety. Record failures and unavailable tooling honestly.

## Review handoff

[PR #1](https://github.com/sairam7775/os-differential-regression-tester/pull/1)
is a retrospective full-code review. Its base branch holds the pre-import commit;
its head holds the reviewed code/documentation. It does not target `main`, which
already contains the import. Merging it is not a rollout of fixes to `main`.

The installed Claude Code CLI completed a separate read-only review of local
`main` at `c357030247fff93cbda2b3fad57fbdb5b79d3a3d`. The fixes were
verified against that snapshot and exercised with focused regressions. Claude
reviewed the functional patch at `102b3e5`, then the follow-up changes addressed
navigation failure classification, approved app dialogs, and semantic comparison
noise. Future reviews should record the reviewed commit, severity, source
location, trigger, impact, and regression test.

## Real-device acceptance after stabilization

Record the tested commit, tool/driver versions, authorized devices, matched app
version/build, verified OS/build difference, environment, and test-data setup.
Keep serials, credentials, hierarchy, and screenshots private. Verify launch,
capture, reset, navigation replay, report/exit-code consistency, and binary
preservation. No generic printing, pairing, firmware, purchase, or destructive
operations belong in automatic safe-mode acceptance. iOS needs macOS, two real
iPhones, valid WDA signing, and honest non-deterministic reset reporting unless
a verified external reset mechanism is available.
