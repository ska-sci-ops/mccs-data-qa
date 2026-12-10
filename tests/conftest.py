import pytest


@pytest.fixture(autouse=True)
def _no_disk_cache(monkeypatch):
    """Tests write files straight to disk and read them back at once, which the report UI's shared disk cache
    (disk.disk_cache for DISK_TTL s, disk.set_cache until the set changes) would hide; test_disk_cache tests the
    caches themselves."""
    try:
        from mccs_data_qa.reports.ui import disk
    except ImportError:  # No nicegui: the report UI tests skip themselves
        return
    monkeypatch.setattr(disk, 'DISK_TTL', 0.0)
    monkeypatch.setattr(disk, 'SET_CACHE_ON', False)
