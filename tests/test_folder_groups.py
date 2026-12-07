from pathlib import Path

from mccs_data_qa.reports.ui.report_page import date_groups


def names(groups):
    """Sections as (label, count, children) with folder names, for readable asserts."""
    return [(g[0], g[1], names(g[2])) if isinstance(g, tuple) else g.name for g in groups]


def test_date_groups():
    """ Year, month and day sections only for 5+ folders; small groups, undated and other prefixes stay flat. """
    day = [f'set_2025-04-05_{i}' for i in range(5)]
    small = [f'set_2025-04-06_{i}' for i in range(4)]
    other = ['set_2025-05-01_1']
    runs = [f'run_2025-04-05_{i}' for i in range(3)]
    paths = [Path(n) for n in ['misc', *runs, *day, *small, *other]]

    assert names(date_groups(paths)) == [
        'misc',
        *runs,  # Same date as the sets, but too few runs for a section
        ('set_2025', 10, [
            ('set_2025-04', 9, [('set_2025-04-05', 5, day), *small]),
            *other,
        ]),
    ]


def test_single_section_collapses():
    """ A year all in one month shows the month alone; a month all in one day shows the day alone. """
    day = [f'run_2026-11-27_{i}' for i in range(6)]
    assert names(date_groups([Path(n) for n in day])) == [('run_2026-11-27', 6, day)]
