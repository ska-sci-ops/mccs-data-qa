"""test_channel_at: sweeps that start at different frequencies are compared at the same frequency."""

from types import SimpleNamespace

import astropy.units as u
import numpy as np
import pytest

pytest.importorskip('ska_ost_low_uv')
from mccs_data_qa.reports.report import channel_at  # noqa: E402


def test_channel_at():
    s8 = SimpleNamespace(name='s8-1', f=np.linspace(100, 350, 321) * u.MHz)
    s9 = SimpleNamespace(name='s9-1', f=np.linspace(50, 350, 385) * u.MHz)
    i8, i9 = channel_at(s8, 160), channel_at(s9, 160)
    assert (i8, i9) == (77, 141)
    assert s8.f[i8] == s9.f[i9]
    assert channel_at(s8, 50) == 0  # Below the sweep: its first channel
