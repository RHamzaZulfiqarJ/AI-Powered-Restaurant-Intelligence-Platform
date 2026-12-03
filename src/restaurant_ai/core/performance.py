"""Process-level performance tuning.

Measured in Module 1.2: on hybrid Intel CPUs (P-cores + E-cores), Windows may
schedule the Python process on efficiency cores. PyTorch eager inference is
CPU-bound on kernel launches, so YOLO26n latency rose from 10 ms (P-cores) to
36 ms (E-cores) on the dev machine. Pinning the inference process to the
performance cores removes that variance.
"""

from __future__ import annotations

import logging

import psutil

logger = logging.getLogger(__name__)


def parse_cpu_list(spec: str) -> list[int]:
    """Parse ``"0-7,12,14-15"`` into a sorted, de-duplicated list of CPU indices."""
    cpus: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = int(start_text), int(end_text)
            if start > end:
                raise ValueError(f"invalid CPU range '{part}'")
            cpus.update(range(start, end + 1))
        else:
            cpus.add(int(part))
    if not cpus or min(cpus) < 0:
        raise ValueError(f"invalid CPU list '{spec}'")
    return sorted(cpus)


def apply_cpu_affinity(spec: str | None) -> list[int] | None:
    """Pin the current process to the CPUs in ``spec`` (no-op when ``spec`` is empty).

    Returns the applied CPU list, or ``None`` when nothing was changed.
    """
    if not spec:
        return None
    cpus = parse_cpu_list(spec)
    available = psutil.cpu_count(logical=True) or 0
    invalid = [c for c in cpus if c >= available]
    if invalid:
        raise ValueError(f"CPUs {invalid} do not exist (machine has {available} logical CPUs)")
    process = psutil.Process()
    if not hasattr(process, "cpu_affinity"):  # e.g. macOS
        logger.warning("CPU affinity is not supported on this platform; ignoring")
        return None
    process.cpu_affinity(cpus)
    logger.info("Pinned process to CPUs %s", spec)
    return cpus
