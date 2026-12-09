"""test_sensitivity_images: station_sensitivity.py's --delete-images removes the image step's large HDF5 files."""

import pytest


@pytest.fixture
def sens():
    return pytest.importorskip('mccs_data_qa.reports.station_sensitivity')


def test_delete_images(sens, tmp_path):
    prefix = str(tmp_path / 's8-1')
    for suffix in sens.HPX_SUFFIXES:
        (tmp_path / f's8-1{suffix}').write_bytes(b'x' * 10)
    kept = tmp_path / 's8-1_sensitivity.hkl'
    other = tmp_path / 's8-2_hpx_diff.h5'
    kept.touch()
    other.touch()

    assert sens.delete_images(prefix) == 30
    assert sorted(p.name for p in tmp_path.iterdir()) == ['s8-1_sensitivity.hkl', 's8-2_hpx_diff.h5']
    assert sens.delete_images(prefix) == 0  # Already gone: nothing to do


def test_delete_images_flag(sens):
    p = sens.build_parser()
    assert not p.parse_args(['--caldir', 'c', '--datadir', 'd']).delete_images
    assert p.parse_args(['--caldir', 'c', '--datadir', 'd', '--delete-images']).delete_images
