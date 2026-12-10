# Changelog

Notable changes to mccs-data-qa, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
The report UI shows this file under Reviewer > About.

## [Unreleased]

### Added

- Custom report tasks: `mccs-report-ui --tasks FILE` (or `$MCCS_REPORT_UI_TASKS`) adds report scripts from a YAML
  tasks file as cards on every set, with forms, Run, Batch, queue, logs and reports like the built-in reports. Scripts
  can be `.py` files or modules. See `docs/custom_tasks.md`.
- A card whose script fails to import says why (*Cannot load its options: …*) instead of *Loading options…*.
- Header navigation, the same on every page of the report UI: Reports, Calibration browser, Queue, Job history and
  Observation log, in that order, with the page shown underlined and marked `aria-current="page"`.
- The header stays in place while you switch between pages, and the rest of the page cross-fades (a cross-document
  view transition, in Chromium-based browsers and Safari 18.2+; other browsers load the page as before).
- Reviewer menu > About: the versions of mccs-data-qa, ska-low-mccs-calibration and ska-ost-low-uv, where each was
  installed from (git branch and commit), and this changelog.

## [0.1.0] - 2026-12-10

First version as mccs-data-qa (renamed from mccs-spider-search on 2026-10-26), with the report scripts moved in from
ska-ost-low-uv.

### Added

- Report UI (`mccs-report-ui`), built on NiceGUI:
  - Reports page: folder browser with collapsible date sections, set tags and search, a table view of a folder's
    sets, task cards per report, and Item, Log, Report and Files tabs for each run.
  - Calibration browser: browse, convert (optionally lossy) and delete calibration sets, update the database, and flag
    sets whose files are no longer on disk.
  - Job history page: every finished job in a filterable grid, with logs in a dialog.
  - Observation log page: every row of `latest.csv`.
  - Queue menu: several job queues, several jobs at once, move-to-top and run-now, memory use per run.
  - Batch runs across sets; resume of calibration runs after a UI restart; several UIs can share one root.
  - QA marks per station with reviewer initials, kept per browser.
- Reports: StefCal calibration, MCCS station calibration (`ska-low-mccs-calibration`, incl. sun-ext and
  `--reuse-cal`), delay fit and delay comparison, Sun holography (with `--eep` correction), station sensitivity, and
  Diagnose (per-antenna fault checks, written as Parquet for trends across sets).
- `mccs-convert-set`: convert a calibration set to UVX by Set ID, writing `calibration_set.yaml`.
- `organize_sweeps` to file loose sweeps into set folders, and `compress_reports` to tar a set's reports.
- `--min-baseline` StefCal cut (15 m by default for Sun-only calibrations); HEALPix and compressed EEPs as `--beam`
  choices; NSIDE as a report option.
- Real-sweep test fixture and end-to-end test.

### Changed

- Set IDs are derived from the UTC date and LST, and set folders are named `set_<date>_<LST>`.
- Sun holography defaults to 160 MHz, clear of the milsat band.
- The report channel is picked by frequency, not index.
- The browsed folder and selected set are kept per browser, not shared by every user.
- Reports limit their parallel workers, to leave GPU and host memory free.
- A set's files are read again only when they change.

### Fixed

- Resume checkpoints repeating the first channel across the band.
- Clear errors for cal files with repeated channel frequencies, and for missing EB paths.
- Channels with no MCCS EEP within 3 MHz are flagged instead of failing the run.
- Reports carry on when a plot or a station fails on bad data.
- Report file links work under a proxy prefix, e.g. JupyterHub.
- astropy no longer re-downloads the IERS-A table on every run.

## Before 0.1.0 (mccs-spider-search), 2024-11 to 2026-10

- `mccs-spider`: search the MCCS HDF5 metadata into a CSV database, with pb-id and error columns and support for the
  AA1 EB IDs.
- `mccs-analyse`: the calibration sets workbook, with UTC, Perth local time and day/night columns, and sweep QA that
  accepts the daytime file counts.
- A Panel search app (`app.py`) and notebooks to browse the database.
