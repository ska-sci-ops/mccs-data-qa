"""test_resources: limit_workers() fits parallel workers to free GPU and host memory."""

import pytest
from mccs_data_qa.reports import resources


@pytest.fixture
def memory(monkeypatch):
    """Fake a GPU of 20 GiB with `free` GiB free, and `ram` GiB of host memory available."""
    for var in ('XLA_PYTHON_CLIENT_MEM_FRACTION', 'XLA_PYTHON_CLIENT_PREALLOCATE', 'JAX_PLATFORMS'):
        monkeypatch.delenv(var, raising=False)

    def set_memory(free=19.0, ram=170.0, gpu=True):
        monkeypatch.setattr(resources, 'gpu_memory_gib', lambda: (20.0, free) if gpu else None)
        monkeypatch.setattr(resources, 'ram_available_gib', lambda: ram)

    return set_memory


def test_fits_all(memory, monkeypatch):
    memory()
    assert resources.limit_workers(4, 10, gpu_gib=1.7, ram_gib=9) == 4
    assert float(resources.os.environ['XLA_PYTHON_CLIENT_MEM_FRACTION']) == pytest.approx(1.7 / 20, abs=1e-4)
    assert resources.os.environ['XLA_PYTHON_CLIENT_PREALLOCATE'] == 'true'


def test_no_more_workers_than_tasks(memory):
    memory()
    assert resources.limit_workers(4, 2, gpu_gib=1.7, ram_gib=9) == 2


def test_gpu_limits_workers(memory):
    """NSIDE 256: ~5.6 GiB pools; 19 GiB free less the 2 GiB reserve fits two."""
    memory(free=19.0)
    assert resources.limit_workers(4, 10, gpu_gib=5.6, ram_gib=26) == 2


def test_ram_limits_workers(memory):
    memory(ram=50.0)  # (50 - 8 reserve) // 26
    assert resources.limit_workers(4, 10, gpu_gib=1.7, ram_gib=26) == 1


def test_gpu_full_raises(memory):
    memory(free=3.0)
    with pytest.raises(resources.InsufficientMemory, match='GPU has 3.0'):
        resources.limit_workers(4, 10, gpu_gib=5.6, ram_gib=9)


def test_no_gpu_skips_gpu_check(memory):
    memory(free=0.0, gpu=False)
    assert resources.limit_workers(4, 10, gpu_gib=5.6, ram_gib=9) == 4
    assert 'XLA_PYTHON_CLIENT_MEM_FRACTION' not in resources.os.environ


def test_user_fraction_kept(memory, monkeypatch):
    """A fraction set by the user sets the pool, and the worker count follows from it."""
    memory(free=19.0)
    monkeypatch.setenv('XLA_PYTHON_CLIENT_MEM_FRACTION', '0.4')
    assert resources.limit_workers(4, 10, gpu_gib=1.7, ram_gib=9) == 2
    assert resources.os.environ['XLA_PYTHON_CLIENT_MEM_FRACTION'] == '0.4'


def test_own_fraction_not_taken_for_users(memory):
    """A second call sizes its own pool, rather than reading the first call's as a user setting."""
    memory(free=19.0)
    assert resources.limit_workers(4, 10, gpu_gib=1.7, ram_gib=9) == 4
    assert resources.limit_workers(4, 10, gpu_gib=5.6, ram_gib=9) == 2
    assert float(resources.os.environ['XLA_PYTHON_CLIENT_MEM_FRACTION']) == pytest.approx(5.6 / 20, abs=1e-4)


def test_cpu_only_work(memory):
    """Work that doesn't need the GPU runs jax on the CPU, whatever the GPU has free."""
    memory(free=0.0)
    assert resources.limit_workers(4, 10, gpu_gib=None, ram_gib=4) == 4
    assert resources.os.environ['JAX_PLATFORMS'] == 'cpu'
    assert 'XLA_PYTHON_CLIENT_MEM_FRACTION' not in resources.os.environ


def test_cpu_only_keeps_users_platform(memory, monkeypatch):
    memory()
    monkeypatch.setenv('JAX_PLATFORMS', 'cuda')
    resources.limit_workers(4, 10, gpu_gib=None, ram_gib=4)
    assert resources.os.environ['JAX_PLATFORMS'] == 'cuda'


def test_sky_model_estimates():
    # Pools that ran GSM simulation, imaging and StefCal on an A4500 without running out of memory
    assert resources.sky_model_gpu_gib(128) == pytest.approx(1.7, abs=0.05)
    assert resources.sky_model_gpu_gib(256) == pytest.approx(5.6, abs=0.1)
    assert resources.sky_model_gpu_gib(128, eep=True) > resources.sky_model_gpu_gib(128) + 1


def test_cpu_platform_has_no_gpu(monkeypatch):
    monkeypatch.setenv('JAX_PLATFORMS', 'cpu')
    assert resources.gpu_memory_gib() is None


def test_cpu_only_jax_has_no_gpu(monkeypatch):
    """An NVIDIA GPU with a CPU-only jax install doesn't limit the workers."""
    monkeypatch.delenv('JAX_PLATFORMS', raising=False)
    monkeypatch.setattr(resources, 'jax_has_cuda', lambda: False)
    assert resources.gpu_memory_gib() is None


def test_no_nvidia_smi_has_no_gpu(monkeypatch):
    monkeypatch.delenv('JAX_PLATFORMS', raising=False)
    monkeypatch.setattr(resources.shutil, 'which', lambda _: None)
    assert resources.gpu_memory_gib() is None


def test_failing_nvidia_smi_has_no_gpu(monkeypatch):
    """nvidia-smi present but the driver isn't loaded."""
    monkeypatch.delenv('JAX_PLATFORMS', raising=False)
    monkeypatch.setattr(resources, 'jax_has_cuda', lambda: True)
    monkeypatch.setattr(resources.shutil, 'which', lambda _: '/usr/bin/nvidia-smi')

    def fail(*a, **k):
        raise resources.subprocess.CalledProcessError(9, 'nvidia-smi')

    monkeypatch.setattr(resources.subprocess, 'run', fail)
    assert resources.gpu_memory_gib() is None


def test_sensitivity_estimates():
    sens = pytest.importorskip('mccs_data_qa.reports.station_sensitivity')
    # Pools that ran the GPU steps on an A4500 without running out of memory
    assert sens.worker_gpu_gib(128) == pytest.approx(1.7, abs=0.05)
    assert sens.worker_gpu_gib(256) == pytest.approx(5.6, abs=0.1)
    # Image cubes grow 4x from NSIDE 128 to 256: ~9 and ~26 GiB for a full sweep
    assert sens.worker_ram_gib(128, 385) == pytest.approx(8.6, abs=0.2)
    assert sens.worker_ram_gib(256, 385) == pytest.approx(25.6, abs=0.3)
