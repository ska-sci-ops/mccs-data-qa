# Custom report tasks

A custom task is a report script you add to the report UI (`mccs-report-ui`) without changing mccs-data-qa. You
write the script and describe it in a YAML **tasks file**. The UI then shows it as a card on every calibration set,
next to the built-in reports, and runs it the same way:

- an **Options** form built from the script's argparse parser;
- **Run** and **Batch** (the same options on many sets), through the shared reports queue and its Queue menu;
- the **Log** tab, which streams the script's output, and the **Report** tab, which shows its `index.html`;
- resume after a UI restart, the History page, and the report's icon in the set grid.

The code is in `mccs_data_qa/reports/ui/custom_tasks.py` and the tests are in `tests/test_custom_tasks.py`.

## Quick start

1. Write a script that follows the [script contract](#script-contract). Test it from the command line:

   ```bash
   python my_task.py --datadir sweeps/set_2026-09-15_144 --eb '*' --outdir /tmp/try
   ```

2. Describe it in a tasks file, e.g. `ui-tasks.yaml`:

   ```yaml
   tasks:
     - name: my_task
       script: my_task.py          # relative to this file
       icon: science
       title: My task
       desc: One line on what it shows.
   ```

3. Start (or restart) the UI with the file:

   ```bash
   mccs-report-ui --root sweeps --tasks ui-tasks.yaml
   ```

   You can give `--tasks` more than once. Without it, the UI reads `$MCCS_REPORT_UI_TASKS` (files separated by `:`).
   The tasks file is read only at startup, so restart the UI after you change it.

## Tasks file

The file holds a top-level `tasks:` list with one mapping per task. Its cards appear after the built-in ones, in file order.

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | Card key and report folder, `<set>/reports/<name>/`. Lower-case letters, digits and `_`, starting with a letter. It can't be a built-in report (`quicklook`, `calibration`, `delay_fit`, `delay_compare`, `holo_suncal`, `sensitivity`, `diagnose`) or `convert`. |
| `script` | yes | A `.py` file, relative to the tasks file (or absolute), or a dotted module (`mypkg.my_task`) importable in the UI's environment. |
| `icon` | yes | [Material icon](https://fonts.google.com/icons) name, e.g. `science`, `show_chart`, `sensors`. |
| `title` | yes | Card title. |
| `desc` | yes | One-line description, shown on the card. |
| `picks` | no | `''` (default): no calibration run. `optional`: the card has a calibration-run picker, and the picked run, if any, is passed as `--caldir`. `one`: a run must be picked; the card is disabled on sets without one, and the job waits in the queue until that run has its cal files. |
| `priority` | no | `true` queues the task ahead of the other reports, like Quicklook. |
| `day_only` | no | `true` disables the card on night-time sets (Sun down). |
| `two_integrations` | no | `true` disables the card on sets with one integration per channel. |

A bad entry (unknown key, missing field, name clash, missing script) is logged at startup and skipped, and the
other tasks still load. A file that can't be read is logged and ignored.

## Script contract

The UI runs a `.py` task as `python FILE ARGS` and a module task as `python -m MODULE ARGS`. In both cases:

**It must**

- define `build_parser()`, returning an `argparse.ArgumentParser` with `--datadir`, `--eb` and `--outdir`. Use
  `mccs_data_qa.reports.report.input_parser(__doc__, outdir='<name>')`, which also adds `--stations` and
  `--ignore-static-flags`;
- accept `--caldir` if the task's `picks` is `optional` or `one`;
- run only under `if __name__ == '__main__':`. The UI imports the script at startup to read its parser, so imports
  and module-level code must be quick and free of side effects;
- write `<outdir>/index.html`, which the Report tab shows. Put PNGs, CSVs and other files beside it; the Files tab
  lists them, and relative links work;
- exit 0 on success and non-zero on failure, in which case the card shows `failed (code)`.

**The UI passes** `--datadir=<set>`, `--eb=*` and `--outdir=<set>/reports/<name>`, and `--caldir <run>` when a
calibration run is picked. After them come the options from the form that differ from their defaults. These set-derived
options are hidden in the form: `datadir`, `eb`, `outdir`, `caldir`, `delay_caldir`, `fitdir`, `db`.

**Form fields** come from the parser's arguments:

| argparse argument | Form field |
|---|---|
| `action='store_true'` | switch |
| `choices=(...)` | select (`nargs='+'`/`'*'`: multi-select) |
| `type=int` / `type=float` | number |
| `nargs='+'` / `'*'` without choices | text, space-separated |
| `nargs='?'` with `const` | switch plus value |
| anything else | text |

Other actions (`append`, `count`, `store_false`, …) are not supported: the card says *Cannot load its options*.
Argument groups become form sections, and `help` becomes the tooltip.

**Environment.** The script runs with the UI's Python (the same venv), in its run folder as working directory, with
`MPLBACKEND=Agg` and `PYTHONUNBUFFERED=1`. A `.py` task's own folder is on `sys.path`, so it can import modules
beside it. Its stdout and stderr go to the Log tab and to `<outdir>/run.log`. A tqdm bar shows as the progress line.
Cancelling a run kills its whole process group.

**Helpers worth reusing** (`mccs_data_qa.reports.report`): `find_station_files(parser, args)` (one UVX file per
station, honouring `--stations`), `read_station(fn, ignore_static_flags)`, `write_report(path, title, info, tabs,
version)` (the same tabbed page as the built-in reports), `guarded_tab(...)` (a section that raises becomes an error
card instead of failing the report), `figs(...)`, `table(...)`, `args_table(...)` and `metadata_table(...)`.

## Limits

- One run folder per set: a re-run overwrites `reports/<name>/` after asking. Built-in reports with several runs
  per set (Calibration, Sun holography) name their run folders in code.
- No custom card bodies or extra buttons (like Delay fit's *Fit new*), and no picking several runs
  (`picks: many`). Those still need code in `report_ui.py`/`calsets.py`.
- `--cal-model` is treated specially by the UI (fields that show only for some models, and run naming), so don't
  reuse that option name in a custom task.
- The report page's nav bar (from `write_report`) links only the built-in reports.
- The tasks file is trusted configuration: it names programs that the UI runs. The UI listens only on 127.0.0.1.

## Troubleshooting

| Symptom | Cause |
|---|---|
| No card | The entry was skipped (look for `task N skipped:` in the UI's startup log), or the UI wasn't restarted, or it was started without `--tasks`. |
| Card says *Cannot load its options: …* | Importing the script or calling `build_parser()` raised; the message says why. Run `python -c "import runpy; runpy.run_path('my_task.py').get('build_parser')()"` to reproduce it. |
| Run fails straight away with a usage error | The script's parser rejects the arguments the UI passes. Check that it has `--datadir`, `--eb`, `--outdir` (and `--caldir` with `picks`). |
| Report tab stays empty | The script didn't write `<outdir>/index.html`. |

## Why the built-in reports aren't in a tasks file

Only the card metadata of the built-in reports is declarative: script, icon, title, description, and which runs
they read. Their behaviour depends on code keyed on their names. That code names calibration run folders from the
StefCal options, writes `delay_fit/<run>` folders, adds the Fit new / Refit all / Compare all buttons, draws the
custom Calibration card, marks station QA after a quicklook, and resumes a calibration with `--reuse-cal`. Moving the
metadata to YAML would split each report between a YAML file and that code, and would save little. Custom tasks register
into the same `SCRIPTS`/`INFO` tables as the built-ins, so the two can be merged later if custom tasks gain
the features that the built-ins need.
