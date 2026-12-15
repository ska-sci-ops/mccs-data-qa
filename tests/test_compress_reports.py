"""test_compress_reports: zipping a set's reports for the report UI's downloads."""

import zipfile

from mccs_data_qa.compress_reports import EXCLUDE_EXT, RUN_EXCLUDE_EXT, zip_folder


def test_zip_folder(tmp_path):
    s = tmp_path / 'set_2026-12-11_164'
    run = s / 'reports' / 'calibration' / 'sun-ext'
    run.mkdir(parents=True)
    for f in ('index.html', 'gains.png', 's8-1.cal', 's8-1_hpx_t0.h5'):
        (run / f).write_text(f)
    (s / 'eb-1_s8-1_sweep.uvx').write_text('data')  # Outside reports/: never zipped
    out = tmp_path / 'out.zip'
    assert zip_folder(s / 'reports', out, s.parent, EXCLUDE_EXT) == 2
    assert sorted(zipfile.ZipFile(out).namelist()) == [
        'set_2026-12-11_164/reports/calibration/sun-ext/gains.png',
        'set_2026-12-11_164/reports/calibration/sun-ext/index.html',
    ]
    # One run keeps its cal files
    assert zip_folder(run, out, s.parent, RUN_EXCLUDE_EXT) == 3
    assert 'set_2026-12-11_164/reports/calibration/sun-ext/s8-1.cal' in zipfile.ZipFile(out).namelist()
