# Automated test scope and baseline results

Install `requirements.txt` in the tool-local virtual environment, then run:

```bash
python -m unittest discover -s tests -v
python -m unittest discover -s tests -p test_market_mode.py -v
python -m unittest discover -s tests -p test_hardening.py -v
python -m unittest discover -s tests -p test_regressions.py -v
```

Use `.\.venv\Scripts\python.exe` on Windows or `./.venv/bin/python` on POSIX
to avoid selecting the wrong interpreter. Tests use synthetic hierarchy/images/JSON, temporary
directories, and fake/mocked drivers/processes; they do not operate real devices.

| Module | Main coverage |
| --- | --- |
| `test_market_mode.py` | Version/build/origin/OS/model/environment gates, preinstalled runtimes, metadata parsing |
| `test_hardening.py` | Deny precedence, truncation, fingerprints, missing ordinals, replay failures, reset, traces, XML/report validity, permissions, timeouts/lock helper |
| `test_regressions.py` | Empty checkpoints, baseline/candidate execution failure, duplicate hierarchy nodes, HTML escaping, readiness order, path resolution |
| `test_screen_map.py` | Approval, checkpoint identity, device-input gates, stable capture and keep-open navigation |
| `test_scenario_file.py` | Excel template, legacy compatibility, approved exports, and workbook PNG references |
| `test_dashboard.py` | Local requests, job binding, screen maps, manual preparation, cancellation, expiry, restoration retry and device binding |
| `test_design.py` | Visual outcomes, named and workbook references, mixed PNG sizes, density hints, screenshot integrity and restoration on failure |

```mermaid
flowchart LR
    Unit["Unit tests: parser and validity rules"] --> Virtual["Emulator or simulator: live Appium workflow"]
    Virtual --> Physical["Physical device: hardware and real OS evidence"]
```

For example, use a unit test to check that an Excel checkpoint resolves its PNG.
Use an emulator run to verify the resulting capture, report, and viewport
restoration. A store-build comparison on two real phones also needs physical
identity and version/build evidence.

The original Windows/Python 3.14.7 attempt returned exit 1: 14 passing methods,
one test-method error, two module-discovery errors, and `Ran 17 tests`.
Pillow (`PIL`) was missing for two modules; the iOS metadata test's partial
Appium mock failed to supply options imports. Installation was attempted but
unavailable in this environment. This is not a passing full-suite baseline.

An earlier revision passed **138 tests**, with zero failures, errors, or skips.
The tests use installed Appium and Selenium clients, with scoped mocks for
driver and process calls. Separate Android emulator runs exercised navigation,
viewport matching and restoration, and Excel-selected Figma references.

See the [December 18 verification record](../docs/REVIEW_FIXES_2026-12-18.md)
for current local results. The optional browser check runs with
`.venv/bin/python tests/browser_dashboard.py`. Set `CHROME_BIN` if Chrome or
Chromium is installed outside its usual location. It uses an isolated profile
and synthetic inventory on loopback.

See the [baseline assessment](../docs/BASELINE_ASSESSMENT.md) for historical evidence
and the [UI Review guide](../docs/UI-Review-Guide.pdf) for operating limits. Passing synthetic tests cannot establish real-device or printer safety.
