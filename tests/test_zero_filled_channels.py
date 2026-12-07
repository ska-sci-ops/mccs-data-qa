from types import SimpleNamespace

import numpy as np

from mccs_data_qa.reports.report import zero_filled_channels


def _uvx(provenance):
    return SimpleNamespace(name='s8-6', data=SimpleNamespace(sizes={'frequency': 3}), provenance=provenance)


def test_zero_filled_channels():
    # read_uvx gives the converter's list back as an int array
    assert zero_filled_channels(_uvx({'flagged_channels': np.array([1])})).tolist() == [False, True, False]
    # Files converted before the key existed flag nothing
    assert not zero_filled_channels(_uvx({})).any()
