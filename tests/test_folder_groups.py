from pathlib import Path

from mccs_data_qa.reports.ui.report_page import date_groups


def names(groups):
    """Sections as (label, count, children) with folder names, for readable asserts."""
    return [(g[0], g[1], names(g[2])) if isinstance(g, tuple) else g.name for g in groups]


def test_date_groups():
    """ Every dated folder goes in a year, month and day section, however few share it; undated ones stay flat. """
    day = [f'set_2025-04-05_{i}' for i in range(5)]
    small = [f'set_2025-04-06_{i}' for i in range(2)]
    other = ['set_2025-05-01_1']
    runs = [f'run_2025-04-05_{i}' for i in range(3)]
    paths = [Path(n) for n in ['misc', *runs, *day, *small, *other]]

    assert names(date_groups(paths)) == [
        'misc',
        ('run_2025-04-05', 3, runs),  # Same date as the sets, but another prefix: its own section
        ('set_2025', 8, [
            ('set_2025-04', 7, [('set_2025-04-05', 5, day), ('set_2025-04-06', 2, small)]),
            ('set_2025-05-01', 1, other),  # A month with one day shows the day alone
        ]),
    ]


def test_single_set_gets_a_section():
    """ A set alone on its date still gets a section, so the list is grouped by date throughout. """
    assert names(date_groups([Path('set_2025-01-23_053')])) == [('set_2025-01-23', 1, ['set_2025-01-23_053'])]


def test_single_section_collapses():
    """ A year all in one month shows the month alone; a month all in one day shows the day alone. """
    day = [f'run_2026-11-27_{i}' for i in range(6)]
    assert names(date_groups([Path(n) for n in day])) == [('run_2026-11-27', 6, day)]
