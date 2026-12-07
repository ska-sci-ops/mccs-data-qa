import numpy as np

from mccs_data_qa.reports.report import _runs, cal_files


def test_runs_groups_contiguous_flags():
    f = np.array([50.0, 50.8, 51.6, 52.3, 53.1])
    assert _runs(np.array([True, True, False, False, True]), f) == '50.0&ndash;50.8, 53.1'
    assert _runs(np.zeros(5, bool), f) == 'none'


def test_unreadable_cal_keeps_its_link_and_download(tmp_path):
    p = tmp_path / 's8-1.cal'
    p.write_text('not hdf5')
    out = cal_files([p], tmp_path, ['(from x.uvx)'])
    assert 'href="s8-1.cal" data-dialog="cal-0"' in out
    assert 'href="s8-1.cal" download' in out
    assert '<dialog id="cal-0"' in out and 'contents failed' in out
    assert '(from x.uvx)' in out
