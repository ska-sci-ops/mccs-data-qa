"""delay_compare.py: Compare the delay fits of several calibration runs, by station and per pair of runs.

Reads each run folder of `{station}_delay.cal` files in --fitdir (written by delay_fit_report.py) and writes
`<outdir>/index.html`: a summary table, each station's fits per run, and each run's delays against every other's.

Usage:
    python -m mccs_data_qa.reports.delay_compare --fitdir reports/delay_fit --outdir reports/delay_compare
"""

import argparse

from mccs_data_qa.reports.delay_fit_report import delay_fit_summary


def build_parser() -> argparse.ArgumentParser:
    """Command-line argument parser."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--fitdir', required=True, help='Folder of delay fit run folders, from delay_fit_report.py')
    p.add_argument('--outdir', default='delay_compare', help='Output directory for the report')
    # The report UI passes every report the set's files; a comparison reads only the fits
    p.add_argument('--datadir', help=argparse.SUPPRESS)
    p.add_argument('--eb', help=argparse.SUPPRESS)
    return p


def main():
    """CLI entry point: write the comparison page."""
    args = build_parser().parse_args()
    index_fn = delay_fit_summary(args.fitdir, args.outdir, compare=True)
    print(f'Wrote {index_fn}' if index_fn else f'No delay fits in {args.fitdir}')


if __name__ == '__main__':
    main()
