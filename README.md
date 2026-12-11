# mccs-data-qa

* mccs_data_qa/ (`mccs-spider`): Runs on MCCS server, extracts HDF5 file metadata and creates database.
* mccs_data_qa/analyse.py (`mccs-analyse`): Builds the analysis workbook (sweep QA, coverage histograms, calibration sets) from `db/latest.csv`.
* mccs_data_qa/convert_set.py (`mccs-convert-set`): Converts every sweep in a calibration set to UVX, with a `calibration_set.yaml`. `mccs-convert-eb` converts a single EB. Both take `--lossy [STEP]` for quantised (lossy) crosses.
* mccs_data_qa/reports/: Scripts for QA reports (quicklook, stefcal, delay fit and comparison, Sun holography, sensitivity, diagnose) on calibration sets, and in reports/ui/ (`mccs-report-ui`) the web UI that runs them.
* app.py: Runs on scs server, simple Panel app to view the MCCS observation database.

### Usage

To update the database, run `mccs-spider` on the MCCS server. 

To do so: 
* login to the Juptyerhub at https://k8s.mccs.low.internal.skao.int/jupyterhub/
* open a new terminal session
* cd `/home/jovyan/shared/Danny/mccs-spider-search`
* run `mccs-spider --analyse` (after `uv pip install .`; add `--no-skip-existing` to re-spider everything; `--analyse` also rebuilds the workbooks below)

This will spider the files and create the database (a CSV file). This file is uploaded to 
acacia via rclone:

```
rclone copy db/latest.csv SKAO:/aa05/mccs-spider-search/db/
```

To build the analysis workbook from the database:

```
mccs-analyse [db/latest.csv] [out.xlsx] [calibration.xlsx]
```

Sweeps are QA'd on file count: 385 (64-448), or the daytime ranges 321 (128-448), 298 (128-425) and 362 (64-425).


### Reports

The reports need python 3.12+ (the install pulls ska-ost-low-uv from GitLab):

```
uv pip install .
```

Convert a calibration set, then browse to its parent folder in the report UI:

```
mccs-convert-set 614 --out-dir sweeps
mccs-report-ui --root sweeps    # then open http://127.0.0.1:8080
```

Or convert from the UI: start it with the database folder (and the DAQ folder, if not `/home/jovyan/daq-data`),

```
mccs-report-ui --root sweeps --db db [--daq-dir /home/jovyan/daq-data]
```

then open **Browse sets** in the header. It lists every set in `db/calibration_sets.xlsx`, with
per-column filters, a search box, CSV export, the set QA marked in the report UI, and a Convert button per
row. Conversions go into `--root` with the Convert options. **Update database** runs `mccs-spider --analyse`
(spider, then `mccs-analyse`, then the acacia upload, which a switch can turn off) and reloads the table. Its
checkboxes pick **Spider new folders** and/or **Update file availability** (re-check which observations are still
on the server, for the On disk column; `--no-spider` / `--no-check-exists` on the command line). These jobs run
one at a time, alongside the reports, and show with them in the header's **Queue** menu on both pages.

A set's **Set** tab has **Delete reports** (keeps the data, conversion log and set QA mark) and **Delete set**
(the whole folder; type its name to confirm). Both only work on sets inside `--root` with nothing running or
queued on them.

Tag sets, e.g. `#dcp-night-comparison`, in the **Set** tab or the set panel on Browse sets (unconverted
sets too). Tags are kept in `db/set_tags.json` by folder name, so they survive Delete set and re-conversion and go
up with the acacia upload. Search `#dcp-night-comparison` or filter the **Tags** column to find them; the folder
list shows a set's tags on hover.

A Set ID is the set's UTC date and LST, `yyyymmdd` then LST in 0.1 hr (2026-09-15 at LST 14.4 is
`20260915144`, converted into `set_2026-09-15_144/`), so deleting or adding data never renumbers other
sets. Folders converted under the old sequential IDs (`set12_...`) are renamed once with `python -m mccs_data_qa.migrate_set_ids --sweeps-dir sweeps --dry-run`
(drop `--dry-run` to apply), then rerun `mccs-analyse`.

Add your own report scripts as cards on every set with a YAML tasks file: `mccs-report-ui --root sweeps --tasks
ui-tasks.yaml`. Each task gets an Options form built from its argparse parser, Run, Batch, the queue, Log and Report
tabs, like the built-in reports. See [docs/custom_tasks.md](docs/custom_tasks.md) for the file format and what the
script must do.

QA marks record the reviewer's initials, set from the
settings menu (cog) in the header and kept per browser. Jobs record them too, shown in the Queue menu and History. Report and Convert
options are kept per browser.

Several people can each run their own UI on the same `--root`. A report or conversion another UI is running shows
as *running elsewhere*: no other UI starts a job in its folders, deletes its set or its calibration run, until it
ends. Each UI saves its running and queued jobs in `<root>/.ui-queues/` as they change, so after a crash or restart
it offers to resume them.

On the MCCS JupyterHub, start the UI from a hub terminal and open it through jupyter-server-proxy,
at `https://k8s.mccs.low.internal.skao.int/jupyterhub/user/<name>/proxy/8080/` (`mccs-report-ui` prints the path). If `pip show jupyter-server-proxy` finds nothing, `pip install --user
jupyter-server-proxy` and restart your server from the Hub Control Panel. The UI stops when the
terminal closes or the server is culled; `nohup mccs-report-ui --root sweeps > report_ui.log 2>&1 &`
keeps it past the terminal.

Each script also runs on its own, e.g. `python -m mccs_data_qa.reports.run_stefcal --help`.

The Diagnose task checks every antenna of a set and reports the ones that look faulty. In daytime data it
phases the station up on the Sun and finds antennas missing from the aperture; with a calibration run it
also finds antennas whose phase differs from their neighbours', the sign of an antenna out of position or
a cable on the wrong input. It compares each baseline's correlation with that of baselines of similar
length to find swapped polarisations and dead inputs, compares bandpasses across the station, follows
power and correlation across integrations, and, with a calibration run, looks for poor or outlying delay
fits. The report lists every failure with its likely cause, shows a pass, warn or fail matrix of all
antennas, and writes the failures to `issues.csv`. `--freq-mhz` sets the frequency used for the holography,
UV distance and time checks.

For trends, Diagnose also writes `antennas.parquet`, with one row per station, antenna and pol: every
measured value, whether it failed or not, and each check's grade (0 pass, 1 warn, 2 fail, empty when not run
or flagged). `checks.parquet` says which checks ran on each station, and why not. From the UI, copies go to
`db/diagnose/{antennas,checks}/<set>.parquet`, out of reach of Delete reports; a re-run of a set replaces its
file. To read every set:

```python
import pandas as pd
from pathlib import Path

df = pd.concat(map(pd.read_parquet, Path('db/diagnose/antennas').glob('*.parquet')), ignore_index=True)
# Every antenna of one station over time, and the failures of a check per set
df.query("station == 's8-1' and pol == 'X'").pivot_table('bp_level_dex', 'obs_utc_start', 'antenna').plot(legend=False)
df[df.grade_uvdist == 2].groupby('set').size()
```

The Calibration task can also run the MCCS station calibration solver with the SFT's GSM, SUN and
SUN_FAST settings (`--cal-model mccs-gsm`, `mccs-sun`, `mccs-sunfast`; `--leakage solve` is the
polarised solve). GSM and SUN need the MCCS EEPs, set as for the SFT notebooks with `$EEP_PATH`,
`$EEP_FILE_NAME` and `$EEP_SUFFIX` (default `.npz`) before starting `mccs-report-ui`. To use the
compressed (spherical-harmonic `.h5`) EEPs instead, set `$POSTX_EEP_DIR` to their folder, e.g.
`export POSTX_EEP_DIR=/path/to/shc-eeps` holding `ska_low_harp.h5` and `ska_low_feko.h5`, and pick
`--mccs-eep compressed-harp` or `compressed-feko` (the "mccs-eep" select in the UI; `regular` is the npz
EEPs). Gridded `.h5` EEPs in the same folder (e.g. `ska_low_feko_grid.h5`, from ska-ost-low-uv's
`hdf5_to_eep_grid.py --codec sz3`) appear as `--mccs-eep gridded-feko`; the solver can't read the int32 grids
of its default codec, and the run refuses them. `$POSTX_EEP_DIR` (several folders may be given, separated by
`:`) also adds the `eep-harp` and `eep-feko` `--beam` choices, and `eep-feko_hpx` for a HEALPix file such as
`ska_low_feko_hpx.h5`; HEALPix files are not `--mccs-eep` choices. The solver's
ska-sdp-* dependencies come from the SKAO index, which `uv` picks up from `pyproject.toml`; with pip,
add `--extra-index-url https://artefact.skao.int/repository/pypi-internal/simple`.
