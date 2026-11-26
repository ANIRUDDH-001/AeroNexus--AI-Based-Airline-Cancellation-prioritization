"""Host-wide admission checks for product core requests and coordinated research jobs."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psutil

MIN_AVAILABLE_RAM = 2 * 1024 ** 3
MIN_WINDOWS_COMMIT_HEADROOM = 3 * 1024 ** 3


class ResourceUnavailable(Exception):
    pass


def require_host_headroom() -> None:
    if psutil.virtual_memory().available < MIN_AVAILABLE_RAM:
        raise ResourceUnavailable("System-wide RAM is under the 2 GiB research and product reserve.")
    if os.name == "nt" and windows_commit_headroom() < MIN_WINDOWS_COMMIT_HEADROOM:
        raise ResourceUnavailable("System-wide Windows commit headroom is under the 3 GiB reserve.")


def windows_commit_headroom() -> int:
    import ctypes
    from ctypes import wintypes

    class PerformanceInformation(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            *[(name, ctypes.c_size_t) for name in (
                "CommitTotal", "CommitLimit", "CommitPeak", "PhysicalTotal", "PhysicalAvailable",
                "SystemCache", "KernelTotal", "KernelPaged", "KernelNonpaged", "PageSize",
            )],
            *[(name, wintypes.DWORD) for name in ("HandleCount", "ProcessCount", "ThreadCount")],
        ]

    data = PerformanceInformation()
    data.cb = ctypes.sizeof(data)
    if not ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(data), data.cb):
        raise ResourceUnavailable("Windows commit headroom could not be checked.")
    return (data.CommitLimit - data.CommitTotal) * data.PageSize


@contextmanager
def compute_slot(path: Path) -> Iterator[None]:
    """Use an OS-held lock so process termination releases capacity after an interrupted run."""
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl

    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ResourceUnavailable("The shared research or product compute slot is in use.") from None
        require_host_headroom()
        yield
        # Closing this handle releases the slot, including after exceptions.
