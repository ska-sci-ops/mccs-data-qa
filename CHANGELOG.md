# Changelog

Notable changes to mccs-data-qa, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
The report UI shows this file under Reviewer > About.

## [Unreleased]

## [0.9.0] - 2026-12-13

### Added

- Imager (Set tab): an all-sky image of one station and channel that redraws as you change it. Pick the station,
  a calibration run (or none: static flags only), the frequency (slider, typed MHz or channel steps, snapped to the
  nearest channel), orthographic or HEALPix (Mollweide), and Stokes I, Stokes IQUV or the instrumental XX, Re XY,
  Im XY, YY panels; Display sets the resolution, grid, colour map, a 0.5-99.5 % clip of each panel's colour scale and
  source labels. Made with postx's `make_image`/`make_healpix` and drawn with `orthview`, `orthview_4pol`, `mollview`
  or `mollview_4pol`; Download PNG saves it. Loaded stations and images are cached, so changing the view only
  redraws. Back end in `mccs_data_qa.reports.ui.imager`.
- Delete UVX (Set tab): deletes a set's UVX files, keeping its yaml, reports, calibration runs and QA marks. Reports
  that need the data then say so until the set is converted again.
- File sizes on the Set tab: a size column in the Files table, and how many files are on disk and their total.
- Set summary (Summary tab on the Reports page, next to Set): one row per station from the reports already run:
  quicklook flags and QA marks; a calibration run's flagged antennas and channels and QA marks; a delay fit run's
  reference antenna, flagged antennas, delay spread and coherence; sensitivity A/T and SEFD (Stokes I, median over
  channels); Diagnose's failing, warning and flagged antenna-pols. Pick the calibration and delay fit run; click a
  cell to open its report; CSV download. Read by `mccs_data_qa.set_summary`, which also works in notebooks.
- Trends page (`trends/`): one station's delay fits across sets. Per antenna, the spread of its delay and its largest
  change, and in which set; a heatmap of antennas against sets of the delay change, delay, coherence or residual; and
  one antenna's value against time, where a point opens that set's delay fit. Pick the calibration run whose delay
  fits to read, the pol and a date range. Delays are relative to each set's median, as the reference antenna can
  differ between sets. Read by `mccs_data_qa.trends`.
- Coverage page (`coverage/`), from `latest.csv`: every set at its date and LST (converted, not converted, failed),
  successful sweeps per LST hour by day and night, successful sweeps per month and station, data volume by mode, and
  the sets still on the server but not converted, oldest first. Filter by date range and stations. Read by
  `mccs_data_qa.coverage`.
- Convert a single sweep from the Observation log: each correlator sweep has a Convert button, which converts that
  observation on its own as a run (`mccs-convert-set <set> --obs <observation> --station <station>`), into
  `run_<date>_<LST>`, or `run_<date>_<LST>_<station>` when its set has other observations. The Run column links to
  the converted run. The convert options are shared with Browse sets.
- `mccs-analyse` writes `Perth Local Time (AWST)` and `Day/Night (AWST)` into `latest.csv`, after `UTC Start`. The
  Observation log shows UTC start, Perth time, Day/Night and LST first (working out the local time for older CSVs).
- Station health: a From and To date for the heatmap.
- Station health page (`health/`, in the QA menu): Diagnose's per-antenna grades across every set in
  `<db>/diagnose/antennas/`.
  - *Failing now* lists the antenna-pols failing in each station's newest set, as new, persistent (with the date they
    started failing and for how many sets) or failing in the only set that graded them, plus those that recovered.
    It has search, filters and CSV download.
  - A heatmap of one station and pol shows its antennas against its sets, coloured by worst grade.
  - Clicking an antenna shows its history: a measured value against time, and each set's grades. A row opens that
    set's Diagnose report.
  - The tables are read by `mccs_data_qa.health`, which also works in notebooks.
- The Observation log has a Set column, from `calibration_sets.xlsx`. Click it to open the set on the Reports page if
  it is converted, else on Browse sets, filtered to it.
- Download reports as a zip:
  - *Download reports* on the Set tab: every report of the set, without the data files (`.h5`, `.hkl`, `.cal`,
    `.uvx`), as `compress_reports` leaves them out.
  - *Download run* on the Files tab: one run, keeping its cal files.
  - The zips go to a temporary folder, never into the set, and are deleted after an hour.
- Compare several sets in a notebook: tick sets in the Browse sets grid (converted sets only) or in the Reports
  page's sets table, then click Analyse. It writes a notebook to `<notebook dir>/compare/` from a template that takes
  `SET_DIRS` (built in: *Compare sets*, *Blank, several sets*) and opens it in JupyterLab, through the hub in
  JupyterHub. When some ticked sets lack stations most of the others share (e.g. one sweep of other stations), the
  dialog names them and offers to leave them out, or to keep them with the stations most sets have.

### Changed

- The Set tab's *Analyse in a notebook* button and its dialog are now *Analyse (Jupyter)*. Its buttons are, in
  order, Imager, Analyse (Jupyter), Download reports and *Tidy*, a menu holding Delete reports, Delete UVX and Delete
  set, least to most destructive.
- Header: Reports, then a *Browse* menu (Browse sets, Observation log), a *QA* menu (Station health, Trends,
  Coverage), Queue and History. *Calibration browser* is renamed *Browse sets* and *Job history* is renamed *History*.
- Browse sets lists only sets of several observations. The *Show single-station sweeps* switch is gone: a single
  sweep converts from the Observation log, as a run.
- The reviewer button in the header is a settings cog with no initials; the initials are still set in its menu, next
  to About.
- Delay fits reference phases to the station mean by default (`--ref-ant mean`; `--ref-ant auto` gives the old single
  reference antenna) in the delay fit, Sun holography and Diagnose reports. With one reference antenna, its own
  departure from a delay line appeared, negated, in every other antenna's residual (the stripes common to all rows of
  the Residuals plot) and added its variance to every residual rms, which could hide bad antennas and channels. On
  the 2026-12-10 sets, S8-1's median residual rms fell from 6.3/9.0 to 4.3/6.3° (X/Y) and S9-1's from 15.5/16.2 to
  2.7/3.0°, exposing a faulty smartbox. The Residuals caption states the reference used.
- The report UI is titled *MCCS Data QA* (header, browser tab and About), not *SKA-Low UV reports*.
- The Report tab is now *Reports*, and opening it with no run picked shows the item's first report (a set's
  calibration summary if it has one), not an empty tab.

### Fixed

- A download the browser cancels before its first byte no longer logs `RuntimeError: No response returned.`
- The resume toast's job list scrolls inside a card capped to the window, so a long queue keeps its buttons in view,
  and Resume no longer raises "The parent element this slot belongs to has been deleted".
- Deleting a calibration run no longer raises "The parent element this slot belongs to has been deleted": the run
  list's refresh removed the row the delete handler ran in before it could notify. Importing a run and deleting a
  set or its reports now run the same way, in the page rather than the clicked button's row.

## [0.8.0] - 2026-12-10

### Added

- Notebooks on a set: a Notebook button on the report page and *Analyse in a notebook* on the set page write a Jupyter
  notebook from a template, with the set's paths filled in, and open it in a running JupyterLab (through the hub in
  JupyterHub). Built-in templates: Blank, Set overview, Compare calibration runs and Diagnose trends across sets.
  `--notebook-dir` (default `./notebooks`, must be outside `--root`) says where they are written, and
  `--notebook-templates DIR` adds or replaces templates. Templates are notebooks or jupytext percent-format scripts
  with a `parameters` cell, as in papermill.
- `mccs_data_qa.calset`: `open_set()` and `open_sets()` give a calibration set's stations, UVX files and report runs,
  with loaders for calibration solutions, delay fits, diagnose tables and sensitivity, for use in notebooks and
  scripts. Read-only, and loads without nicegui.
- The `notebook` extra now also installs nbformat, nbclient, nbconvert and ipykernel.
- Custom report tasks: `mccs-report-ui --tasks FILE` (or `$MCCS_REPORT_UI_TASKS`) adds report scripts from a YAML
  tasks file as cards on every set, with forms, Run, Batch, queue, logs and reports like the built-in reports. Scripts
  can be `.py` files or modules. See `docs/custom_tasks.md`.
- A card whose script fails to import says why (*Cannot load its options: …*) instead of *Loading options…*.
- Header navigation, the same on every page of the report UI: Reports, Calibration browser, Queue, Job history and
  Observation log, in that order, with the page shown underlined and marked `aria-current="page"`. The header stays in
  place while you switch pages, and the rest of the page cross-fades (a cross-document view transition, in
  Chromium-based browsers and Safari 18.2+).
- Reviewer menu > About: the versions of mccs-data-qa, ska-low-mccs-calibration and ska-ost-low-uv, where each was
  installed from (git branch and commit), and this changelog.
- Observation log page listing every row of `latest.csv`.
- Diagnose results are written as Parquet, for trends across sets.
- Stations outside AA1 are accepted, falling back to a compact grid.

### Changed

- Several report UIs can share a root safely, and the queue is saved as it changes.
- Reports limit their parallel workers, to leave GPU and host memory free.
- A set's files are read again only when they change, not every few seconds.
- The browsed folder and selected set are kept per browser, not shared by every user.
- Sun holography defaults to 160 MHz, clear of the milsat band.

### Fixed

- Station sensitivity results (`*_sensitivity.hkl`) can be read back: DataFrames were pickled, which `hkl.load`
  refuses to read, so they are now stored as column names plus a float array. Files written before this need
  `--steps sens` rerun.

## [0.7.0] - 2026-12-09

### Added

- Delay comparison of picked calibration runs, fitting any missing delay fits first, and batched over every
  calibration run of each set.
- `--delete-images` for station sensitivity, to drop the large HDF5 images.
- HEALPix EEPs as `--beam` choices, and several EEP folders can be read.
- UTC and LST start in the Sun holography report.

### Fixed

- The Sun holography card opens the run that exists instead of saying *Not run from the UI yet*.
- astropy no longer re-downloads the IERS-A table on every run.

## [0.6.0] - 2026-12-07

### Added

- Run several jobs at once, and a Job history page: every finished job in a filterable grid, with logs in a dialog.
  Every page is linked from the header, and job logs moved to Job history.
- Resume of calibration runs after a UI restart; batch runs redo runs that did not finish.
- Delay fit split from its comparison, with *Fit new* and *Refit all*.
- `--min-baseline` StefCal cut (15 m by default for Sun-only calibrations); `holo_suncal` 6 m baseline cut and
  `--eep` correction, with EEP holography runs shown in the UI.
- Sun-ext calibration, and a move to ska-ost-low-uv 0.7.0.
- Tags on sets, and search of the folder list and tables.
- Timesteps per set; the report stays in view beside a long task list.
- Folder list grouped into collapsible date sections; a download button on each row of a set's Files table; a cal
  file's contents in a modal, with download buttons.
- `--reuse-cal` in the Calibration options.
- Real-sweep test fixture script and an end-to-end test.

### Changed

- The report UI is split into a page template and reusable parts, in `reports/ui/`.
- The report channel is picked by frequency, not index.
- Zero-filled sweep channels are flagged in the cal and sensitivity analysis.
- Report options are checked before queueing.
- The `reports` extra is folded into the main dependencies.

### Fixed

- Resume checkpoints repeating the first channel across the band.
- Clear error for cal files with repeated channel frequencies.
- Folder rows overlapping; tags and single-run folders; a slow UI.
- A hidden `--min-baseline` is ignored; the workbook shows as loading.

## [0.5.0] - 2026-11-30

### Added

- Batch runs across sets, with per-run memory monitoring, and more sets visible at once in the batch dialog.
- Diagnose report that checks every antenna for faults, with holography suspects marked by hollow, labelled markers.
- Calibration browser: a table view of the folder's sets, sets whose files are no longer on disk flagged, delete sets,
  and a loading overlay while the grid loads.
- One Queue menu in the header; the browser page renamed *Calibration browser*.
- `ska-low-mccs-calibration` from its `dev-combined` branch; the reports' direct dependencies and a pytest dev group
  declared.
- 1×2 or 2×2 station plot grids for fewer than 5 stations.

### Changed

- Set IDs are derived from the UTC date and LST, so they stay stable, and set folders are named `set_<date>_<LST>`,
  placed by their UVX files.
- Station ID is taken from the first readable correlation file.
- Only `correlation*.hdf5` files in an EB are converted.
- Python 3.12 is required for reports.

### Fixed

- Reports carry on when a plot or a station fails on bad data.
- The EB path that is missing is named, instead of *list index out of range*.
- *Update database* never queueing again; the import name refreshes when the source set changes.
- Options hidden for the cal model are no longer passed by the report UI.
- Set names running under the report icons in the folder panel.

## [0.4.0] - 2026-11-23

### Added

- MCCS station calibration (`ska-low-mccs-calibration`) as a report, with calibration import and station selection.
- Calibration sets page in the report UI, with lossy conversion as an explicit switch.
- Move-to-top and run-now for the queues.
- Phase fit offset can be pinned to 0; `--n-expected` accepts a comma-separated list.

### Fixed

- Channels with no MCCS EEP within 3 MHz are flagged instead of failing the run.
- Sets page timeout; openpyxl and pandas are imported eagerly, to avoid a thread import race.

## [0.3.0] - 2026-11-05

Renamed from mccs-spider-search to mccs-data-qa on 2026-10-26, with the report scripts moved in from
ska-ost-low-uv.

### Added

- Report UI (`mccs-report-ui`), built on NiceGUI: task cards per report and Item, Log, Report and Files tabs for each
  run. Reports: StefCal calibration, delay fit, Sun holography and station sensitivity.
- `organize_sweeps` to file loose sweeps into set folders, and `compress_reports` to tar a set's reports without large
  data files.
- SKAO-SYS_REQ-2135 A/T requirement on sensitivity plots, with legends below the axes.
- NSIDE as a selectable option in the calibration and sensitivity report tasks.

### Fixed

- Report file links work under a proxy prefix, e.g. JupyterHub, and the inline view uses page-relative URLs.

## [0.2.0] - 2026-10-06

### Added

- `mccs-convert-set`: convert a calibration set to UVX by Set ID, handling the `correlator_data` subdirectory and
  writing `calibration_set.yaml` (set details, file list, args) to the set folder. (A notebook to browse
  `calibration_sets.xlsx` with interactive filters followed on 2026-10-16.)

### Changed

- Sweep QA accepts the daytime file counts (321, 298 and 362).

## [0.1.0] - 2026-10-05

First packaged version (as mccs-spider-search): `pyproject.toml`, CLI flags and a hardened spider.

### Added

- `mccs-spider`: pb-id and error columns, and CLI flags.
- `mccs-analyse`: the calibration sets workbook, with UTC, Perth local time and day/night columns.

## Before 0.1.0 (mccs-spider-search), 2024-11 to 2026-10

- `mccs-spider`: search the MCCS HDF5 metadata into a CSV database, with support for integer station IDs and, from
  2026-09, the AA1 EB IDs.
- A Panel search app (`app.py`) and notebooks to browse the database.
