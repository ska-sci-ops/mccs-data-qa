"""delay_compare.py: Compare the delay fits of chosen calibration runs, by station and per pair of runs.

Each --caldir is a calibration run folder (written by run_stefcal.py or holo_suncal.py). Its delay fit is read from
`<fitdir>/<run name>/{station}_delay.cal`, as delay_fit_report.py writes it; a run with no delay fit there is fitted
first, with the delay fit options below, and added to fitdir's own summary page. Writes `<outdir>/index.html`: a
summary table, each station's fits per run, and each run's delays against every other's.

Without --caldir, compares every delay fit already in --fitdir, fitting nothing.

Usage:
    python -m mccs_data_qa.reports.delay_compare --fitdir reports/delay_fit --outdir reports/delay_compare \\
        --caldir reports/calibration/RUN1 reports/calibration/RUN2 --datadir DIR --eb 'eb-*'
"""

import argparse
from pathlib import Path

from mccs_data_qa.reports.delay_fit_report import add_fit_args, delay_fit_summary, fit_cal_runs
from mccs_data_qa.reports.report import parse_flag_freqs


def build_parser() -> argparse.ArgumentParser:
    """Command-line argument parser."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    io = p.add_argument_group('input and output')
    io.add_argument('--fitdir', required=True, help='Folder that holds the delay fit run folders written by '
                                                    'delay_fit_report.py')
    io.add_argument(
        '--caldir',
        nargs='+',
        help='Calibration run folders to compare (two or more); a run without a delay fit in --fitdir is fitted first '
        '(default: every delay fit in --fitdir)',
    )
    io.add_argument('--outdir', default='delay_compare', help='Directory to write the report to')
    # Only for the antenna position plots of runs fitted here; the report UI fills them in from the set
    io.add_argument('--datadir', help='Folder that holds the UVX station files, which the reports of runs fitted here need')
    io.add_argument('--eb', default='*', help='Glob pattern that selects the station files')
    add_fit_args(p)
    return p


def main():
    """CLI entry point: fit the runs that have no delay fit yet, then write the comparison page."""
    p = build_parser()
    args = p.parse_args()
    fitdir = Path(args.fitdir)
    runs = None
    if args.caldir:
        runs = [Path(d).name for d in args.caldir]
        if len(set(runs)) < len(runs):
            p.error(f'Each --caldir needs a different folder name: {args.caldir}')
        if len(runs) < 2:
            p.error('Give two or more calibration runs to compare')
        missing = [d for d in args.caldir if not any((fitdir / Path(d).name).glob('*_delay.cal'))]
        if missing:
            print(f'There is no delay fit yet for {", ".join(Path(d).name for d in missing)}: fitting them now')
            try:
                fit_cal_runs(missing, fitdir, args.datadir, args.eb, args, parse_flag_freqs(p, args.flag_freqs))
            except ValueError as e:
                p.error(str(e))
            # The Delay fit page lists the new fits too
            print(f'Wrote {delay_fit_summary(fitdir)}')
        else:
            print(f'Every run already has a delay fit in {fitdir}')
    index_fn = delay_fit_summary(fitdir, args.outdir, compare=True, runs=runs)
    print(f'Wrote {index_fn}' if index_fn else f'There are no delay fits in {fitdir}')


if __name__ == '__main__':
    main()
