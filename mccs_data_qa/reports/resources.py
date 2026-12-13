"""resources: Limit parallel workers to the GPU and host memory available, so a run can't starve the desktop.

Each jax worker process holds its own GPU memory pool, which grows in chunks and is not returned until the process
exits. Several workers sharing a GPU that also drives the display can fill it and freeze the machine.
`limit_workers()` sizes the run to fit before any worker starts:

    n_jobs = limit_workers(n_jobs, n_tasks, gpu_gib=1.7, ram_gib=8)

It caps each worker's jax pool at `gpu_gib` and preallocates it, so a worker that needs more fails with
RESOURCE_EXHAUSTED instead of taking memory the display needs, and other GPU jobs started later see it as used.
With gpu_gib=None (work that doesn't need the GPU) the workers run jax on the CPU. Set JAX_PLATFORMS=cpu to skip
the GPU check, or XLA_PYTHON_CLIENT_MEM_FRACTION to choose the cap yourself.
"""

import importlib.metadata
import os
import shutil
import subprocess

from loguru import logger

GPU_RESERVE_GIB = 2.0  # Left free for the display and other processes
RAM_RESERVE_GIB = 8.0
# Per-process GPU memory outside the jax pool (CUDA context, cuBLAS), measured on an RTX A4500
CUDA_CONTEXT_GIB = 0.35
MIN_POOL_GIB = 1.0  # Smaller pools fail cuBLAS autotuning
# Host memory of a worker holding one station sweep: 1.2-1.9 GiB measured on 8 channels, plus ~1.6 GiB for the
# visibilities of a 385-channel, two-integration sweep
WORKER_RAM_GIB = 4.0

_fraction_set = None  # XLA_PYTHON_CLIENT_MEM_FRACTION as limit_workers() last set it, to tell it from a user's


def sky_model_gpu_gib(nside: int = 128, eep: bool = False) -> float:
    """jax pool (GiB) for a station worker that simulates the sky model, images, or runs StefCal, 256 antennas.

    Peak jax use measured on an RTX A4500 with the AEP is 1.1-1.2 GiB at NSIDE 128 and 3.1-3.9 GiB at 256
    (GSM simulation, healpix imaging, StefCal), ~0.27 GiB plus a part that scales with the pixel count. Per-antenna
    EEPs add their (n_ant, 2, 2, n_pix) complex64 Jones array, ~0.75 GiB at NSIDE 128, plus temporaries (estimated,
    not measured). The pool needs ~30% more than the peak, as it fragments.
    """
    scale = (nside / 128) ** 2
    return 1.45 * (0.27 + (0.9 + (1.0 if eep else 0.0)) * scale)


class InsufficientMemory(RuntimeError):
    """Not enough free GPU or host memory for one worker."""


def jax_has_cuda() -> bool:
    """Whether a jax CUDA plugin (jax[cuda12], jax[cuda13], ...) is installed, without starting jax."""
    return any(
        (d.metadata['Name'] or '').lower().replace('_', '-').startswith('jax-cuda')
        for d in importlib.metadata.distributions()
    )


def gpu_memory_gib() -> tuple[float, float] | None:
    """Total and free memory (GiB) of the first GPU from nvidia-smi, or None if jax won't use a GPU."""
    platforms = os.environ.get('JAX_PLATFORMS', '').lower()
    if platforms and not any(p in platforms for p in ('cuda', 'gpu')):
        return None
    if not jax_has_cuda() or shutil.which('nvidia-smi') is None:
        return None
    try:
        out = subprocess.run(
            ['nvidia-smi', '--query-gpu=memory.total,memory.used', '--format=csv,noheader,nounits'],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
        total, used = (float(x) / 1024 for x in out.splitlines()[0].split(','))
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None
    return total, total - used


def ram_available_gib() -> float | None:
    """Available host memory (GiB), or None if psutil is missing."""
    try:
        import psutil
    except ImportError:
        return None
    return psutil.virtual_memory().available / 2**30


def limit_workers(
    n_jobs: int,
    n_tasks: int,
    gpu_gib: float | None,
    ram_gib: float,
    gpu_reserve_gib: float = GPU_RESERVE_GIB,
    ram_reserve_gib: float = RAM_RESERVE_GIB,
) -> int:
    """Number of workers that fit in free GPU and host memory, and set the jax pool size for them.

    Sets XLA_PYTHON_CLIENT_MEM_FRACTION and XLA_PYTHON_CLIENT_PREALLOCATE in os.environ, or JAX_PLATFORMS=cpu
    if gpu_gib is None, which workers inherit. Call it before anything in this process starts jax.

    Args:
        n_jobs (int): Workers asked for.
        n_tasks (int): Tasks to run; there's no point in more workers than tasks.
        gpu_gib (float): jax pool size per worker (GiB), at least its peak use plus ~30% for fragmentation, e.g.
            from `sky_model_gpu_gib()`. None if the work doesn't need the GPU: jax then runs on the CPU.
        ram_gib (float): Peak host memory per worker (GiB).
        gpu_reserve_gib (float): GPU memory to leave free (GiB).
        ram_reserve_gib (float): Host memory to leave free (GiB).

    Returns:
        n_jobs (int): Workers to run, between 1 and the number asked for.

    Raises:
        InsufficientMemory: If one worker doesn't fit.
    """
    n = max(1, min(n_jobs, n_tasks))
    if gpu_gib is None and 'JAX_PLATFORMS' not in os.environ:
        os.environ['JAX_PLATFORMS'] = 'cpu'
        logger.info('jax runs on the CPU: this work does not need the GPU')
    gpu = gpu_memory_gib() if gpu_gib is not None else None
    if gpu is not None:
        total, free = gpu
        global _fraction_set
        user_fraction = os.environ.get('XLA_PYTHON_CLIENT_MEM_FRACTION')
        if user_fraction is not None and user_fraction != _fraction_set:
            pool = float(user_fraction) * total
            logger.info(f'Each worker gets a GPU pool of {pool:.1f} GiB, from XLA_PYTHON_CLIENT_MEM_FRACTION')
        else:
            pool = max(gpu_gib, MIN_POOL_GIB)
            _fraction_set = f'{pool / total:.4f}'
            os.environ['XLA_PYTHON_CLIENT_MEM_FRACTION'] = _fraction_set
        os.environ['XLA_PYTHON_CLIENT_PREALLOCATE'] = 'true'
        per_worker = pool + CUDA_CONTEXT_GIB
        budget = free - gpu_reserve_gib
        fit = int(budget // per_worker)
        if fit < 1:
            raise InsufficientMemory(
                f'GPU has {free:.1f} of {total:.1f} GiB free; one worker needs {per_worker:.1f} GiB plus '
                f'{gpu_reserve_gib:.1f} GiB kept free. Stop other GPU jobs, lower --nside, or set JAX_PLATFORMS=cpu.'
            )
        if fit < n:
            logger.warning(
                f'GPU: {n} workers × {per_worker:.1f} GiB would not fit in {free:.1f} GiB free '
                f'(keeping {gpu_reserve_gib:.1f} GiB); running {fit}'
            )
            n = fit
        logger.info(
            f'GPU: {n} workers × {per_worker:.1f} GiB fit in {free:.1f} GiB free ({total:.1f} GiB total), '
            f'keeping {gpu_reserve_gib:.1f} GiB'
        )

    ram = ram_available_gib()
    if ram is not None:
        fit = int((ram - ram_reserve_gib) // ram_gib)
        if fit < 1:
            raise InsufficientMemory(
                f'{ram:.1f} GiB of RAM is available; one worker needs {ram_gib:.1f} GiB plus {ram_reserve_gib:.1f} GiB '
                'kept free'
            )
        if fit < n:
            logger.warning(
                f'RAM: {n} workers × {ram_gib:.1f} GiB would not fit in {ram:.1f} GiB; running {fit}'
            )
            n = fit
    return n
