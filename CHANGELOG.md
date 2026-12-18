# Changelog

Notable changes to mccs-data-qa, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
The report UI shows this file under Reviewer > About.

## [Unreleased]

### Added

- `mccs-deploy-history REPO [--db db] [--ref main]`: mines ska-low-deploy's git history for what production ran and
  writes site events: releases with the ska-low component versions that changed, TPM FPGA firmware (from the
  ska-low-mccs-spshw image) and CBF Alveo firmware (corr, pss, pst) changes, stations added to or dropped from the
  telmodel, ska-low-tmdata bumps with their commits, and production config changes with the value paths and CBF station
  links. Runs again safely: it updates and drops only its own events. In `mccs_data_qa.deploy_history`.
- Events table: a *Tickets* column (in place of *Antennas*) links every Jira key an event names (SPRTS, SKB, LOW, REL...)
  to jira.skatelescope.org, and *Reference* links its URLs (a GitLab commit shown as project@sha).
- `docs/system_overview.md`: diagrams of the signal path, the control stack and the deployment flow, with the production
  component and firmware versions.

- The calibration sets are also written as Parquet: `mccs-analyse` writes `calibration_sets.parquet` and
  `calibration_set_details.parquet` beside `calibration_sets.xlsx`, and the Browse sets and Observation log pages read
  the Parquet (or an older database's workbook until the next update), which loads faster. `mccs-convert-set` still
  reads the workbook. Both files go up to acacia.

- Update database syncs with acacia: it downloads acacia's `db/` first and merges it into the local one (rows of
  `latest.parquet` by Observation ID and pb-id, blanks filled from the other side, tags unioned, events by id), so
  what the other server added is kept. Where the same cell differs you choose which to keep: the update stops
  (*needs review*, exit code 3), Browse sets shows *Resolve conflicts*, and *Apply and upload* finishes it; on a
  terminal `mccs-spider` asks, or takes `--on-conflict local|remote`. The download in `db/.remote/` is deleted after
  each update. The upload runs `db/rclone` (else `rclone` on the PATH, with `db/rclone.conf` if present), and no longer
  sends the binary, `*.bak*` files or `latest.csv`. In `mccs_data_qa.db_sync`.
- Update database > *Rescan test_executions* (off by default; only where `--test-executions-dir` exists, so the MCCS
  server): runs `mccs-scan-test-executions` before the sync. `mccs-spider` takes `--scan-test-executions`.

- `mccs-scan-test-executions [DIR] [--db db]`: run on the MCCS server (DIR defaults to
  `/home/jovyan/shared/test_executions`), it fills the observation log's *intent*, *notes*, *Observer*
  (`mccs-test-execution`) and *reference* from the notebook runs there, matching each observation to a run by the EB
  id in its `results.json` or file names, else by station and start time. Rows someone filled by hand are left alone.
  In `mccs_data_qa.scan_test_executions`.

- Trends: *Phase offset (deg)* in the Value menu: each delay fit's phase at zero frequency, less the set's circular
  mean over its unflagged antennas (as the reference antenna can differ between sets), wrapped to ±180.

- Report matrix page (QA menu, `matrix/`): every converted set against every report, each cell saying whether it
  is not run, n/a, done, stale, failed, queued or running, with why on hover; Calibration and Sun holography count
  their runs. A report is stale when the set was converted again (its UVX files are newer) or a calibration run it
  read ran again after it ran; each `delay_fit/<run>` is checked against its own calibration run. Imported
  calibration runs are never stale. Click a cell to open the report. *Stale or failed* filters the grid.
  - *Rerun stale* reruns the stale reports of the ticked sets (or of every set shown) with the options each last
    ran with (from its run.json, less `--reuse-cal`); optionally the failed ones too, and the reports that read a
    calibration run being rerun, which wait for it in the queue. A delay fit refits only its stale runs.
  - Each cell gives how long ago its newest run ran, e.g. *done ×2 (1d)*; hover it for each run's name, age,
    state, why and mccs-data-qa version. Columns for the set's AWST start and its set QA mark.
  - A bar on the left of done and stale cells shows the mccs-data-qa version that made them: yellow if older than
    the version picked in the *Version* dropdown (the installed one, or any release in the changelog), else
    green. Runs now record their version and git checkout in run.json (`version`,
    `source`); for older runs it is the newest release (by the changelog's dates) out by the end of the day before
    they started. *Older than* filters to the sets with such reports, and *Rerun stale* can rerun them (a delay fit
    then refits every run it has a fit for).
  - The Reports page cards show *stale* too, and the Calibration card counts its stale runs.
  - In `mccs_data_qa.reports.ui.report_state`.
- Events page (QA menu, `events/`): what happened on site, to explain the QA pages: station construction and
  handover, maintenance, hardware faults and repairs, software and configuration changes, outages, RFI, solar
  activity and weather. Each event has an ID (`EV-<year>-<n>`), title, type, severity (info, minor, major,
  critical), UTC start and end (or a moment, or ongoing), the stations (none for the whole site), optional
  antennas, a reference (ticket or link) and a description, and records who added and last changed it. A timeline
  and a table show them; *Add event*, or a click on a bar or row, opens the form. Kept in `<db>/events.json`
  (`mccs_data_qa.events`, also usable in notebooks), so every UI on the database and the acacia upload see them.
  - Station health, Trends and Coverage draw the events on their charts: an event with a duration as a band in its
    type's colour, a moment as a dashed line, with the details on hover. Their legend's *Events* hides them.

### Fixed

- Trends: the heatmap's colour scale showed its ends with no decimals, so coherence read "1 to 1"; it now shows
  enough to tell them apart (e.g. 0.85 to 1.00), and coherence stops at 1.
- Observation log: the grid sent every row (about 15 MB of JSON for 18,780 observations) over the websocket, which
  could leave it empty behind a proxy. It now pages from the server: the browser asks for 100 rows at a time, and the
  server sorts, filters and searches. The *Run* column cannot be filtered or sorted on any more, and *CSV* downloads
  the rows the grid is filtered, searched and sorted to.

### Changed

- Events page: the timeline and the table are on separate tabs, and the timeline draws each event as a duck in its
  type's colour.
- QA chart overlays: the deploy history's events are a *Deployments* series of their own, hidden until picked in the
  legend, so the charts stay readable.
- The observation log is now `db/latest.parquet`, not `latest.csv`: `mccs-spider` writes it (and a dated
  `<date>.parquet`), and `mccs-analyse` and the report UI read it. An old `latest.csv` is still read until the next
  `mccs-spider` or `mccs-analyse` writes the Parquet, so run one of them once after updating. `pyarrow` is now
  installed on every Python, for the spider on the MCCS host. `LST start (hr)` and `Duration (s)` are numbers in the
  log, not text. `update_db.sh` copies `latest.parquet`. In `mccs_data_qa.obslog`.
- Wording: rewrote the user-facing text (command-line help, tooltips, card descriptions, notices, log messages
  and report captions) so that each line is a sentence with a verb. The text also follows one set of
  conventions: Oxford '-ize' spelling, × for multiplication, sentence-case report titles, and
  'StefCal' and 'HEALPix' throughout. Option names, including `--quantise`, are unchanged.
- Docs: rewrote the README as a guide, with sections for Diagnose and the MCCS station calibration solver, and
  tidied the wording of `docs/custom_tasks.md` and `mccs_data_qa/reports/station_sensitivity.md`.

## [0.9.0] - 2026-12-13

### Added

- Imager (Set tab): added an interactive widget to generate all-sky images of one station and channel, in orthographic
  or HEALPix (Mollweide) projection and in Stokes I, Stokes IQUV or the instrumental XX, Re XY, Im XY and YY. Download
  PNG saves the image. The back end is `mccs_data_qa.reports.ui.imager`.
- Delete UVX (Set tab): added a button that deletes a set's UVX files and keeps its yaml, reports, calibration runs
  and QA marks. Reports that need the data say so until you convert the set again.
- File sizes (Set tab): added a size column to the Files table, and the number of files on disk with their total.
- Set summary (Summary tab on the Reports page, next to Set): added a tab that gives an overview of the reports
  already run, in table format with one row per station. Click a cell to open its report, or download the table as a
  CSV. `mccs_data_qa.set_summary` reads the data and works in notebooks.
- Trends page (`trends/`): added a page that shows one station's delay fits across sets, as per-antenna delay spread, a
  heatmap of antennas against sets, and one antenna's value against time. Delays are relative to each set's median,
  because the reference antenna can differ between sets. `mccs_data_qa.trends` reads the data.
- Coverage page (`coverage/`): added a page, drawn from `latest.csv`, that shows every set at its date and LST
  (converted, not converted or failed), successful sweeps by LST hour, month and station, and data volume by mode. It
  also lists the sets still on the server but not converted. `mccs_data_qa.coverage` reads the data.
- Station health page (`health/`, QA menu): added a page that shows Diagnose's per-antenna grades across every set in
  `<db>/diagnose/antennas/`. *Failing now* lists the antenna-pols failing in each station's newest set (new,
  persistent, failing in the only set that graded them, or recovered), and a heatmap shows one station and polarization
  against its sets, with From and To dates. Clicking an antenna shows its history, and a row opens that set's Diagnose
  report. `mccs_data_qa.health` reads the tables and works in notebooks.
- Convert a single sweep from the Observation log: each correlator sweep now has a Convert button that converts that
  observation on its own, as a run (`mccs-convert-set <set> --obs <observation> --station <station>`). The run goes
  into `run_<date>_<LST>`, or `run_<date>_<LST>_<station>` when its set has other observations, and the Run column
  links to it.
- `mccs-analyse`: now writes `Perth Local Time (AWST)` and `Day/Night (AWST)` into `latest.csv`, after `UTC Start`.
  The Observation log shows UTC start, Perth time, Day/Night and LST first, and works out the local time for older
  CSVs.
- Observation log: added a Set column, from `calibration_sets.xlsx`. Clicking it opens the set on the Reports page if
  it is converted, and otherwise on Browse sets, filtered to it.
- Download as zip: added *Download reports* on the Set tab, which leaves out the data files (`.h5`, `.hkl`, `.cal`,
  `.uvx`), and *Download run* on the Files tab, which keeps the cal files. The zips go to a temporary folder, never
  into the set, and are deleted after an hour.
- Compare several sets in a notebook: added an Analyse button for sets ticked in the Browse sets grid (converted sets
  only) or in the Reports page's sets table. It writes a notebook to `<notebook dir>/compare/` from a template that
  takes `SET_DIRS` (built in: *Compare sets* and *Blank, several sets*) and opens it in JupyterLab. When ticked sets
  lack stations that most of the others share (e.g. one sweep of other stations), the dialog names them and offers to
  leave them out or keep them with the stations most sets have.

### Changed

- On the Set tab, *Analyse in a notebook* and its dialog are now *Analyse (Jupyter)*. The buttons are, in order,
  Imager, Analyse (Jupyter), Download reports and *Tidy*, a menu that holds Delete reports, Delete UVX and Delete set,
  from least to most destructive.
- The header is now Reports, then a *Browse* menu (Browse sets, Observation log), a *QA* menu (Station health, Trends,
  Coverage), Queue and History. *Calibration browser* is renamed *Browse sets* and *Job history* is renamed *History*.
- Browse sets lists only sets of several observations. The *Show single-station sweeps* switch is gone; you now
  convert a single sweep from the Observation log, as a run.
- The reviewer button in the header is now a settings cog with no initials. You still set the initials in its menu,
  next to About.
- Delay fits now reference phases to the station mean by default in the delay fit, Sun holography and Diagnose
  reports (`--ref-ant mean`; `--ref-ant auto` gives the old single reference antenna). With one reference antenna,
  that antenna's own departure from a delay line appeared, negated, in every other antenna's residual (the stripes
  common to all rows of the Residuals plot) and added its variance to every residual rms, which could hide bad
  antennas and channels. On the sets of 10 December 2026, S8-1's median residual rms fell from 6.3/9.0 to 4.3/6.3°
  (X/Y) and S9-1's from 15.5/16.2 to 2.7/3.0°, which exposed a faulty smartbox. The Residuals caption states the
  reference used.
- The report UI is now titled *MCCS Data QA* (header, browser tab and About), not *SKA-Low UV reports*.
- The Report tab is now *Reports*. Opening it with no run picked shows the item's first report (a set's calibration
  summary, if it has one) instead of an empty tab.

### Fixed

- A download that the browser cancels before its first byte no longer logs `RuntimeError: No response returned.`
- The resume toast's job list scrolls inside a card capped to the window, so a long queue keeps its buttons in view,
  and Resume no longer raises "The parent element this slot belongs to has been deleted".
- Deleting a calibration run no longer raises "The parent element this slot belongs to has been deleted". The run
  list's refresh removed the row that the delete handler ran in before the handler could notify. Importing a run and
  deleting a set or its reports now run the same way, in the page rather than in the clicked button's row.

## [0.8.0] - 2026-12-10

### Added

- Notebooks on a set: added a Notebook button on the report page and *Analyse in a notebook* on the set page, which
  write a Jupyter notebook from a template with the set's paths filled in and open it in a running JupyterLab (through
  the hub in JupyterHub). The built-in templates are Blank, Set overview, Compare calibration runs and Diagnose trends
  across sets. `--notebook-dir` (default `./notebooks`, which must be outside `--root`) says where notebooks go, and
  `--notebook-templates DIR` adds or replaces templates. A template is a notebook or a jupytext percent-format script
  with a `parameters` cell, as in papermill.
- `mccs_data_qa.calset`: added `open_set()` and `open_sets()`, which give a calibration set's stations, UVX files and
  report runs, with loaders for calibration solutions, delay fits, diagnose tables and sensitivity. They are
  read-only and load without nicegui.
- `notebook` extra: now also installs nbformat, nbclient, nbconvert and ipykernel.
- Custom report tasks: added `mccs-report-ui --tasks FILE` (or `$MCCS_REPORT_UI_TASKS`), which adds report scripts from
  a YAML tasks file as cards on every set, with forms, Run, Batch, queue, logs and reports like the built-in ones.
  Scripts can be `.py` files or modules; see `docs/custom_tasks.md`.
- Report cards: a card whose script fails to import now says why (*Cannot load its options: …*), instead of *Loading
  options…*.
- Header navigation: added the same links on every page of the report UI: Reports, Calibration browser, Queue, Job
  history and Observation log, in that order. The current page is underlined and marked `aria-current="page"`. The
  header stays in place while you switch pages, and the rest of the page cross-fades (a cross-document view
  transition, in Chromium-based browsers and Safari 18.2+).
- Reviewer menu > About: added a dialog with the versions of mccs-data-qa, ska-low-mccs-calibration and
  ska-ost-low-uv, where each was installed from (git branch and commit), and this changelog.
- Observation log page: added a page that lists every row of `latest.csv`.
- Diagnose: now writes its results as Parquet, for trends across sets.
- Stations outside AA1: now accepted, with a fallback to a compact grid.

### Changed

- Several report UIs can share a root safely, and the queue is saved as it changes.
- Reports limit their parallel workers, to leave GPU and host memory free.
- The UI reads a set's files again only when they change, not every few seconds.
- The browsed folder and selected set are kept per browser, not shared by every user.
- Sun holography defaults to 160 MHz, clear of the milsat band.

### Fixed

- Station sensitivity results (`*_sensitivity.hkl`) can be read back. DataFrames were pickled, which `hkl.load`
  refuses to read, so they are now stored as column names plus a float array. Rerun `--steps sens` for files written
  before this.

## [0.7.0] - 2026-12-09

### Added

- Delay comparison: added a comparison of picked calibration runs that fits any missing delay fits first, and can be
  batched over every calibration run of each set.
- `--delete-images` (station sensitivity): added the option, to drop the large HDF5 images.
- HEALPix EEPs: added as `--beam` choices, and several EEP folders can now be read.
- Sun holography report: now shows UTC and LST start.

### Fixed

- The Sun holography card opens the run that exists, instead of saying *Not run from the UI yet*.
- astropy no longer re-downloads the IERS-A table on every run.

## [0.6.0] - 2026-12-07

### Added

- Jobs: several now run at once, and a new Job history page lists every finished job in a filterable grid, with logs
  in a dialog. Every page is linked from the header, and job logs moved to Job history.
- Resume: calibration runs now resume after a UI restart, and batch runs redo runs that did not finish.
- Delay fit: now split from its comparison, with *Fit new* and *Refit all*.
- `--min-baseline`: added a StefCal cut (15 m by default for Sun-only calibrations). `holo_suncal` gained a 6 m
  baseline cut and an `--eep` correction, with EEP holography runs shown in the UI.
- Sun-ext calibration: added, with a move to ska-ost-low-uv 0.7.0.
- Tags and search: added tags on sets, and search of the folder list and tables.
- Set view: now shows timesteps per set, and the report stays in view beside a long task list.
- Folder list: now grouped into collapsible date sections. Each row of a set's Files table has a download button, and a
  cal file's contents open in a modal with download buttons.
- `--reuse-cal`: added to the Calibration options.
- Tests: added a real-sweep test fixture script and an end-to-end test.

### Changed

- The report UI is split into a page template and reusable parts, in `reports/ui/`.
- The report channel is picked by frequency, not index.
- Zero-filled sweep channels are flagged in the cal and sensitivity analysis.
- Report options are checked before queueing.
- The `reports` extra is folded into the main dependencies.

### Fixed

- Resume checkpoints no longer repeat the first channel across the band.
- Cal files with repeated channel frequencies give a clear error.
- Folder rows overlapping, tags and single-run folders, and a slow UI.
- A hidden `--min-baseline` is ignored, and the workbook shows as loading.

## [0.5.0] - 2026-11-30

### Added

- Batch runs: added runs across sets, with per-run memory monitoring, and more sets visible at once in the batch
  dialog.
- Diagnose report: added a report that checks every antenna for faults, with holography suspects marked by hollow,
  labelled markers.
- Calibration browser: added a table view of the folder's sets, a flag on sets whose files are no longer on disk,
  deletion of sets, and a loading overlay while the grid loads.
- Queue: now one menu in the header, and the browser page is renamed *Calibration browser*.
- Dependencies: `ska-low-mccs-calibration` is now installed from its `dev-combined` branch, and the reports' direct
  dependencies and a pytest dev group are declared.
- Station plots: added 1×2 or 2×2 grids for fewer than 5 stations.

### Changed

- Set IDs are derived from the UTC date and LST, so they stay stable, and set folders are named `set_<date>_<LST>`
  and placed by their UVX files.
- Station ID is taken from the first readable correlation file.
- Only `correlation*.hdf5` files in an EB are converted.
- Python 3.12 is required for reports.

### Fixed

- Reports carry on when a plot or a station fails on bad data.
- The error for a missing EB path names the path, instead of saying *list index out of range*.
- *Update database* no longer fails to queue again, and the import name refreshes when the source set changes.
- The report UI no longer passes options hidden for the cal model.
- Set names no longer run under the report icons in the folder panel.

## [0.4.0] - 2026-11-23

### Added

- MCCS station calibration (`ska-low-mccs-calibration`): added as a report, with calibration import and station
  selection.
- Calibration sets page: added to the report UI, with lossy conversion as an explicit switch.
- Queues: added move-to-top and run-now.
- The phase fit offset can now be pinned to 0, and `--n-expected` accepts a comma-separated list.

### Fixed

- Channels with no MCCS EEP within 3 MHz are flagged instead of failing the run.
- The sets page no longer times out, and openpyxl and pandas are imported eagerly, to avoid a thread import race.

## [0.3.0] - 2026-11-05

Renamed from mccs-spider-search to mccs-data-qa on 26 October 2026, with the report scripts moved in from
ska-ost-low-uv.

### Added

- Report UI (`mccs-report-ui`): added, built on NiceGUI, with task cards per report and Item, Log, Report and Files
  tabs for each run. Reports: StefCal calibration, delay fit, Sun holography and station sensitivity.
- `organize_sweeps`: added, to file loose sweeps into set folders. `compress_reports` tars a set's reports without
  large data files.
- Sensitivity plots: now show the SKAO-SYS_REQ-2135 A/T requirement, with legends below the axes.
- NSIDE: added as a selectable option in the calibration and sensitivity report tasks.

### Fixed

- Report file links work under a proxy prefix (e.g. JupyterHub), and the inline view uses page-relative URLs.

## [0.2.0] - 2026-10-06

### Added

- `mccs-convert-set`: added, to convert a calibration set to UVX by Set ID. It handles the `correlator_data`
  subdirectory and writes `calibration_set.yaml` (set details, file list, args) to the set folder. A notebook to
  browse `calibration_sets.xlsx` with interactive filters followed on 16 October 2026.

### Changed

- Sweep QA: now accepts the daytime file counts (321, 298 and 362).

## [0.1.0] - 2026-10-05

First packaged version (as mccs-spider-search), with `pyproject.toml`, CLI flags and a hardened spider.

### Added

- `mccs-spider`: added pb-id and error columns, and CLI flags.
- `mccs-analyse`: added the calibration sets workbook, with UTC, Perth local time and day/night columns.

## Before 0.1.0 (mccs-spider-search), November 2024 to October 2026

- `mccs-spider` searches the MCCS HDF5 metadata into a CSV database, with support for integer station IDs and, from
  September 2026, the AA1 EB IDs.
- A Panel search app (`app.py`) and notebooks to browse the database.
