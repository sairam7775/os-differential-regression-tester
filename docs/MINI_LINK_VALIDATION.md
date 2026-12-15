# Mini Link connected-device test examples

The December 15, 2026 run used the reviewed UI review code at `8976d85`.
The Pixel 10 Pro Fold and Pixel 10 both had the Play Store build of mini Link
7.1.1 (411). Both reported Android 17, API 37, patch 2026-10-05, and OS build
`CP3A.261005.005/16271449`. The Fold ran the Mini Link+ UI in English with its
printer disconnected. The supplied Settings design shows Japanese text,
version 5.4.0, and a connected-printer indicator. The design revision was unspecified.

## What the tool measured

| Workflow | Result | Evidence |
| --- | --- | --- |
| Standard baseline mapping, Pixel 10 Pro Fold | 5 states, partial | Collection, NEWS, and three walkthrough pages across 12 attempted paths. Reviewed the launch map and exported its approved Excel workbook. |
| Keep-open mapping, Pixel 10 Pro Fold | 4 states, partial | Started in Settings. The app process stayed the same. This map records observed paths for review. |
| Same-device comparison, Pixel 10 | Blocked | Regular mini Link needed onboarding. The Nintendo Switch edition 4.0.2 (130) captured Home and Settings. After onboarding, USB disconnected during the retest. Neither edition was installed on either Android emulator. |
| Scripted and automatic physical OS comparison | INVALID, both runs | The phones shared the same verified OS build. Font scale, screen size, and density also differed. The preflight gate stopped both comparisons before capture. |
| Mini Link on two virtual OS versions | Blocked | The Medium Phone API 35 and Pixel 9a emulators booted. Neither contained mini Link, and the project had no approved mini Link APK or Simulator app to provision. |
| Physical iOS mini Link | Blocked | Xcode intermittently listed an iPhone 17 Pro. The accessible app inventory did not identify the regular mini Link install, and the iPhone became unavailable before an active-app capture could be verified. |
| Excel Figma procedure | FAIL | Home 57.60% and Settings 8.13% at a 0.50% limit. Both viewports were applied and restored. |
| JSON procedure and Figma manifest | FAIL | Settings 8.13% at 720 × 1452 and 320 dpi. Original display settings restored. |
| Approved-screen Figma replay | FAIL | Reached Collection using the approved map. Home changed 57.61% against the supplied PNG. |
| Already-open Figma capture | FAIL | Settings 8.12%. The app was prepared at 720 × 1452 and 320 dpi, and the original display settings were restored after capture. |
| Camera feature selection Figma procedure | FAIL | Reached the Camera menu and verified its title and Match Test entry. Changed pixels measured 8.23%. |
| Supplied connection-help frame | Blocked | The exact connection-help sheet could not be verified. The in-app question mark opened a walkthrough instead. |
| Settings repeatability control | PASS | A second Settings capture matched an earlier app capture at 0.00% after masking the status bar. This reference came from the app capture. |

The Figma FAIL rows show differences from the supplied references within the
measured views. Compare version, language, content, and printer state before
using the results for design acceptance. The repeatability control verifies
that the same test state can reproduce its captured pixels.

## User guides

- [User Guide PDF](OSDiff%20User%20Guide.pdf)
- [User Guide PowerPoint](OSDiff%20User%20Guide.pptx)
- [Walkthrough PowerPoint](OSDiff%20User%20Walkthrough.pptx)

## Screenshots from the run

![The mini Link screen-map review shows the NEWS route and discovered controls](images/dashboard-map-review.png)

![Same-device setup with regular mini Link and the Nintendo Switch edition on the Pixel 10](images/mini-link-editions-setup.png)

![The two-Pixel market comparison stopped at the OS identity gate](images/mini-link-market-gate.png)

![The Excel procedure selects the Mini Link workbook and 320 dpi viewport matching](images/dashboard-figma-excel.png)

![Settings Figma comparison highlighting differences between the supplied design and the installed app](images/figma-diff-fixture.png)

![Camera menu Figma comparison highlighting changes in tiles, borders, and text](images/mini-link-camera-comparison.png)

![Settings repeatability report showing 0.00% changed pixels with a status-bar mask](images/mini-link-settings-repeatability.png)
