# mccs-data-qa

These tools catalogue the SKA-Low MCCS observations, check their quality and report on calibration sets. The package has
five parts:

* mccs_data_qa/ (`mccs-spider`) runs on the MCCS server, extracts the metadata of the HDF5 files and builds the database.
* mccs_data_qa/analyse.py (`mccs-analyse`) builds the analysis workbook (sweep QA, coverage histograms, calibration sets) from `db/latest.parquet`.
* mccs_data_qa/convert_set.py (`mccs-convert-set`) converts every sweep in a calibration set to UVX, with a `calibration_set.yaml`. `mccs-convert-eb` converts a single EB (execution block). Both take `--lossy [STEP]` to store quantized (lossy) cross-correlations.
* mccs_data_qa/reports/ holds the QA report scripts for calibration sets (quicklook, StefCal, delay fit and comparison, Sun holography, sensitivity and diagnose), and reports/ui/ (`mccs-report-ui`) holds the web UI that runs them.
* app.py runs on the SCS server: a simple Panel app to view the MCCS observation database.

## Updating the database

You update the database by running `mccs-spider` on the MCCS server:
* log in to the JupyterHub at https://k8s.mccs.low.internal.skao.int/jupyterhub/
* open a new terminal session
* cd `/home/jovyan/shared/Danny/mccs-spider-search`
* run `mccs-spider --analyse` (after `uv pip install .`). Add `--no-skip-existing` to spider everything again; `--analyse` also rebuilds the workbooks below.

This spiders the files and writes the database, a Parquet file, which is then uploaded to acacia with rclone:

```
rclone copy db/latest.parquet SKAO:/aa05/mccs-spider-search/db/
```

To build the analysis workbook from the database, run

```
mccs-analyse [db/latest.parquet] [out.xlsx] [calibration.xlsx]
```

The calibration sets are written to the workbook (`calibration_sets.xlsx`, for reading in Excel) and to two Parquet files
beside it, which the report UI reads: `calibration_sets.parquet` (one row per set) and `calibration_set_details.parquet`
(one row per observation of a set). `mccs-convert-set` still reads the workbook.

To say which notebook run made each observation, run `mccs-scan-test-executions` on the MCCS server after the spider:

```
mccs-scan-test-executions [/home/jovyan/shared/test_executions] [--db db]
```

It reads the run folders (`<notebook>/<station>_<date>_<time>/`, Perth local time, or `<notebook>/multiple_<ts>/<station>/`)
and fills the observation log's *intent* (from the notebook), *Observer* (`mccs-test-execution`), *reference* (the run
folder, relative to test_executions) and *notes* (the stations of a scheduled multi-station run, and a calibration's
`quality.txt`). An observation belongs to the run whose `results.json` or file names give its EB id, otherwise to the
latest run on its station that started up to 20 minutes (sweeps) or 26 hours (beamformer) before it. A row where someone
already wrote an intent, notes, Observer or reference is left alone; the rest are rewritten on each run, so run it
again after any respider, then upload `db/latest.parquet`.

The Update database menu on Browse sets does the same with **Rescan test_executions** (off by default; it is greyed out where
`--test-executions-dir` does not exist, so on every server but the MCCS one).

To record what production ran, run `mccs-deploy-history` against a pulled checkout of ska-low-deploy:

```
mccs-deploy-history ~/Data/gitlab/ska-low-deploy [--db db] [--ref main]
```

It reads each merge to main that touched production's helmfile or values (`low-aa`, `aa0.5` before Oct 2025) and writes
events to `db/events.json`: releases with the component versions that changed, TPM and CBF firmware changes, stations
added to or dropped from the telmodel, ska-low-tmdata bumps and production config changes. It needs `git`, `yq` and the
public gitlab.com API. It owns the events it makes (`created_by` `mccs-deploy-history`): a run adds, updates and drops
them, so edit them in ska-low-deploy rather than by hand; other events are left alone. The QA charts draw them as a
*Deployments* series, hidden until picked in the legend. `docs/system_overview.md` shows how the deployment, firmware
and hardware fit together.

### Syncing with acacia

The MCCS server and the data analysis server both add to the database, so the upload first downloads acacia's `db/`
and merges it in (`mccs_data_qa/db_sync.py`):

* `latest.parquet`: rows are matched on Observation ID and pb-id; rows on either side are kept, a blank cell is
  filled from the other side, and a cell with two different values is a **conflict**.
* `set_tags.json`: a set's tags are the union of both sides'. `events.json`: events are matched on their id; one that
  differs on the two sides is a conflict.
* Files only on acacia are downloaded. The workbooks are rebuilt from the merged log, then everything goes up; a file
  already on acacia (e.g. a dated snapshot) is never overwritten, except the merged log, tags, events and workbooks.

On a conflict you choose which value to keep. In the report UI the update stops (status *needs review*, exit code 3),
Browse sets shows **Resolve conflicts (n)**, and its dialog takes a Local or Acacia choice per row (or for all);
Apply and upload then runs the update again. From a terminal, `mccs-spider` asks for each conflict (`l`, `r`, or `L`
or `R` for the rest); `--on-conflict local|remote` settles them all one way for a script. Nothing in `db/` changes
until every conflict is settled, and `db/.remote/` (the download) is deleted after each update.

The upload uses the `rclone` binary in `db/` (the MCCS server has none installed globally), else `rclone` on the PATH,
with `db/rclone.conf` if there is one. It never uploads the binary, its config, `*.bak*` files or `latest.csv`.

A sweep passes QA on its file count: 385 files (64–448), or in daytime 321 (128–448), 298 (128–425) or 362 (64–425).


## Reports

The reports need Python 3.12 or later, and the install pulls ska-ost-low-uv from GitLab:

```
uv pip install .
```

Convert a calibration set, then browse to its parent folder in the report UI:

```
mccs-convert-set 614 --out-dir sweeps
mccs-report-ui --root sweeps    # then open http://127.0.0.1:8080
```

You can also convert from the UI. Start it with the database folder, and with the DAQ folder if that is not `/home/jovyan/daq-data`:

```
mccs-report-ui --root sweeps --db db [--daq-dir /home/jovyan/daq-data]
```

Then open **Browse sets** in the header. It lists every set in `db/calibration_sets.parquet`, with
per-column filters, a search box, CSV export, the set QA mark from the report UI, and a Convert button on each
row. Conversions go into `--root`, with the Convert options. **Update database** runs `mccs-spider --analyse`
(the spider, then `mccs-analyse`, then the acacia upload, which a switch can turn off) and reloads the table. Its
checkboxes choose **Spider new folders**, **Update file availability** or both; the second re-checks which observations
are still on the server, for the On disk column (`--no-spider` and `--no-check-exists` on the command line). These jobs run
one at a time, alongside the reports, and appear with them in the header's **Queue** menu on both pages.

A set's **Set** tab has **Delete reports**, which keeps the data, the conversion log and the set QA mark, and **Delete set**,
which deletes the whole folder once you type its name to confirm. Both work only on sets inside `--root` with nothing running or
queued on them.

You can tag sets, e.g. `#dcp-night-comparison`, in the **Set** tab or in the set panel on Browse sets, where unconverted
sets can be tagged too. Tags are kept in `db/set_tags.json` by folder name, so they survive Delete set and re-conversion, and they go
up with the acacia upload. To find tagged sets, search for `#dcp-night-comparison` or filter the **Tags** column; the folder
list shows a set's tags when you hover over it.

A Set ID is the set's UTC date, `yyyymmdd`, followed by its LST (local sidereal time) in units of 0.1 h, so 2026-09-15 at LST 14.4 is
`20260915144`, converted into `set_2026-09-15_144/`. Deleting or adding data therefore never renumbers other
sets. Folders converted under the old sequential IDs (`set12_...`) are renamed once with `python -m mccs_data_qa.migrate_set_ids --sweeps-dir sweeps --dry-run`
(drop `--dry-run` to apply); then rerun `mccs-analyse`.

You can add your own report scripts as cards on every set with a YAML tasks file: `mccs-report-ui --root sweeps --tasks
ui-tasks.yaml`. Each task gets an Options form built from its argparse parser, Run, Batch, the queue, and Log and Report
tabs, like the built-in reports. [docs/custom_tasks.md](docs/custom_tasks.md) describes the file format and what the
script must do.

QA marks record the reviewer's initials, which you set from the
settings menu (cog) in the header and which are kept per browser. Jobs record them too, and the Queue menu and History show them. Report and Convert
options are also kept per browser.

Several people can each run their own UI on the same `--root`. A report or conversion that another UI is running shows
as *running elsewhere*, and until it ends no other UI starts a job in its folders or deletes its set or its calibration run.
Each UI saves its running and queued jobs in `<root>/.ui-queues/` whenever they change, so after a crash or restart
it offers to resume them.

On the MCCS JupyterHub, start the UI from a hub terminal and open it through jupyter-server-proxy,
at `https://k8s.mccs.low.internal.skao.int/jupyterhub/user/<name>/proxy/8080/` (`mccs-report-ui` prints the path). If `pip show jupyter-server-proxy` finds nothing, run `pip install --user
jupyter-server-proxy` and restart your server from the Hub Control Panel. The UI stops when the
terminal closes or the server is culled; `nohup mccs-report-ui --root sweeps > report_ui.log 2>&1 &`
keeps it running after the terminal closes.

Each script also runs on its own, e.g. `python -m mccs_data_qa.reports.run_stefcal --help`.

### Diagnose

The Diagnose task checks every antenna of a set and reports the ones that look faulty. In daytime data it
phases the station up on the Sun and finds antennas missing from the aperture; with a calibration run it
also finds antennas whose phase differs from their neighbours', which is the sign of an antenna out of position or
a cable on the wrong input. It compares each baseline's correlation with that of baselines of similar
length to find swapped polarizations and dead inputs, and it compares bandpasses across the station. It also follows
power and correlation across integrations and, with a calibration run, looks for poor or outlying delay
fits. The report lists every failure with its likely cause, shows a pass, warn or fail matrix of all
antennas, and writes the failures to `issues.csv`. `--freq-mhz` sets the frequency used for the holography,
UV distance and time checks.

For trends, Diagnose also writes `antennas.parquet`, with one row per station, antenna and polarization. Each row holds every
measured value, whether it failed or not, and each check's grade (0 pass, 1 warn, 2 fail, and empty when the check did not run
or the antenna was flagged). `checks.parquet` records which checks ran on each station, and why the others did not. From the UI, copies go to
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

### The MCCS station calibration solver

The Calibration task can also run the MCCS station calibration solver with the SFT's GSM, SUN and
SUN_FAST settings (`--cal-model mccs-gsm`, `mccs-sun`, `mccs-sunfast`; `--leakage solve` is the
polarized solve). GSM and SUN need the MCCS EEPs (embedded element patterns). Set them as for the SFT notebooks, with `$EEP_PATH`,
`$EEP_FILE_NAME` and `$EEP_SUFFIX` (default `.npz`), before starting `mccs-report-ui`.

To use the compressed (spherical-harmonic `.h5`) EEPs instead, set `$POSTX_EEP_DIR` to their folder, e.g.
`export POSTX_EEP_DIR=/path/to/shc-eeps` holding `ska_low_harp.h5` and `ska_low_feko.h5`, and pick
`--mccs-eep compressed-harp` or `compressed-feko` (the 'mccs-eep' select in the UI; `regular` means the npz
EEPs). Gridded `.h5` EEPs in the same folder (e.g. `ska_low_feko_grid.h5`, from ska-ost-low-uv's
`hdf5_to_eep_grid.py --codec sz3`) appear as `--mccs-eep gridded-feko`. The solver can't read the int32 grids
of that script's default codec, so the run refuses them. `$POSTX_EEP_DIR`, which may list several folders separated by
`:`, also adds the `eep-harp` and `eep-feko` `--beam` choices, and `eep-feko_hpx` for a HEALPix file such as
`ska_low_feko_hpx.h5`; HEALPix files are not `--mccs-eep` choices.

The solver's
ska-sdp-* dependencies come from the SKAO index, which `uv` picks up from `pyproject.toml`; with pip,
add `--extra-index-url https://artefact.skao.int/repository/pypi-internal/simple`.
