import pytest


@pytest.fixture(autouse=True)
def _no_disk_cache(monkeypatch):
    """Tests write files straight to disk and read them back at once, which the report UI's shared disk cache
    (disk.disk_cache) would hide for DISK_TTL s; test_disk_cache tests the cache itself."""
    try:
        from mccs_data_qa.reports.ui import disk
    except ImportError:  # No nicegui: the report UI tests skip themselves
        return
    monkeypatch.setattr(disk, 'DISK_TTL', 0.0)
