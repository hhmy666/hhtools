"""Conservative hardware recommendation for local generation concurrency.

This reserves CPU and memory headroom using a simple heuristic; it does not
measure a worker's peak memory or adapt to current system memory pressure.
The user can explicitly choose any supported concurrency from 1 through 8.
"""
from functools import lru_cache
import os
import subprocess
import sys


GIB = 1024 ** 3


def available_cpu_count():
    return getattr(os, 'process_cpu_count', os.cpu_count)() or 1


@lru_cache(maxsize=1)
def total_memory_bytes():
    """Read immutable physical memory capacity with standard-library APIs."""
    try:
        total = os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
        if total > 0:
            return int(total)
    except (OSError, ValueError, AttributeError):
        pass
    if sys.platform == 'darwin':
        try:
            total = int(subprocess.check_output(
                ['/usr/sbin/sysctl', '-n', 'hw.memsize'], timeout=1,
                stderr=subprocess.DEVNULL, text=True).strip())
            if total > 0:
                return total
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return None


def recommend_concurrency(cpu_count, memory_bytes):
    cpus = max(1, int(cpu_count or 1))
    gib = int(memory_bytes) // GIB if memory_bytes is not None and memory_bytes > 0 else None
    # Leave two CPU cores and roughly one 4-GiB unit for the application/system.
    # Four GiB per worker is a conservative planning allowance, not a measured
    # per-template requirement. Unknown physical memory keeps the default cap3.
    memory_limit = max(1, gib // 4 - 1) if gib is not None else 3
    return {'concurrency': min(8, max(1, cpus - 2), memory_limit),
            'rule': {'cpu_headroom': 2, 'memory_gib_per_worker': 4,
                     'memory_headroom_workers': 1, 'total_memory_gib': gib,
                     'available_cpus': cpus}}


def generation_recommendation():
    return recommend_concurrency(available_cpu_count(), total_memory_bytes())
