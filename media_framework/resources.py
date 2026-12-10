"""Operating windows, host preflight, and a shared lock for heavy jobs."""

import csv
import errno
import os
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Callable

from .brands import assert_regular_subpath, is_link_or_junction


class ResourceUnavailable(RuntimeError):
    """A heavy job must wait for a later attempt."""


@dataclass(frozen=True)
class ResourcePolicy:
    windows: tuple[tuple[str, str], ...] = ()
    min_free_ram_bytes: int = 0
    min_free_disk_bytes: int = 0
    lock_file: str = "locks/heavy.lock"
    min_window_minutes: int = 0
    max_gpu_utilization: int | None = None

    def __post_init__(self):
        for name in ("min_free_ram_bytes", "min_free_disk_bytes", "min_window_minutes"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        for window in self.windows:
            if not isinstance(window, (tuple, list)) or len(window) != 2:
                raise ValueError("each operating window needs a start and an end")
            for endpoint in window:
                _minutes(endpoint)
            if window[0] == window[1]:
                raise ValueError("operating window start and end must differ")
        if (
            not isinstance(self.lock_file, str)
            or not self.lock_file.strip()
            or self.lock_file.endswith(("/", "\\"))
        ):
            raise ValueError("lock_file must identify a relative file")
        lock_path = Path(self.lock_file)
        if lock_path.is_absolute() or ".." in lock_path.parts or lock_path.name in {"", ".", ".."}:
            raise ValueError("lock_file must be a relative path inside the workspace")
        gpu = self.max_gpu_utilization
        if gpu is not None and (type(gpu) is not int or not 0 <= gpu <= 100):
            raise ValueError("max_gpu_utilization must be an integer from 0 to 100")


def _minutes(value):
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise ValueError("operating windows use HH:MM local time")
    parsed = time.fromisoformat(value)
    return parsed.hour * 60 + parsed.minute


def _free_ram():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", wintypes.DWORD), ("load", wintypes.DWORD),
                ("total_physical", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
                ("total_page", ctypes.c_uint64), ("available_page", ctypes.c_uint64),
                ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
                ("available_extended_virtual", ctypes.c_uint64),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        return status.available_physical
    return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")


def _free_disk(path):
    return shutil.disk_usage(path).free


def _busy_renderer():
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH", "/FI", "IMAGENAME eq ffmpeg.exe"],
            capture_output=True, text=True, errors="replace", check=True, timeout=10,
        )
        return any(row and row[0].casefold() == "ffmpeg.exe"
                   for row in csv.reader(result.stdout.splitlines()))
    result = subprocess.run(
        ["ps", "-A", "-o", "comm="], capture_output=True, text=True,
        errors="replace", check=True, timeout=10,
    )
    return any(Path(line.strip()).name == "ffmpeg" for line in result.stdout.splitlines())


def _gpu_utilization():
    result = subprocess.run(
        ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, check=True, timeout=10,
    )
    values = [int(line) for line in result.stdout.splitlines() if line.strip()]
    if not values or any(not 0 <= value <= 100 for value in values):
        raise ValueError("invalid GPU utilization")
    return max(values)


@dataclass(frozen=True)
class ResourceProbes:
    free_ram: Callable[[], int] = _free_ram
    free_disk: Callable[[Path], int] = _free_disk
    busy_renderer: Callable[[], bool] = _busy_renderer
    gpu_utilization: Callable[[], int] = _gpu_utilization


def _probe(label, expected_type, probe, *args):
    try:
        value = probe(*args)
        if type(value) is not expected_type or value < 0:
            raise ValueError("invalid probe result")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ResourceUnavailable(f"could not check {label}") from exc
    return value


def check_resources(root, policy=ResourcePolicy(), *, clock=datetime.now,
                    probes=ResourceProbes()):
    """Defer outside a configured window, during another render, or below a minimum."""
    if policy.windows:
        now = clock()
        minute = now.hour * 60 + now.minute + (now.second + now.microsecond / 1_000_000) / 60
        windows = [(_minutes(start), _minutes(end)) for start, end in policy.windows]
        remaining = [(end - start) % 1440 - (minute - start) % 1440 for start, end in windows]
        if not any(value > 0 and value >= policy.min_window_minutes for value in remaining):
            raise ResourceUnavailable("outside the operating windows")
    if _probe("running renderers", bool, probes.busy_renderer):
        raise ResourceUnavailable("another FFmpeg process is running")
    if policy.min_free_ram_bytes:
        ram = _probe("free RAM", int, probes.free_ram)
        if ram < policy.min_free_ram_bytes:
            raise ResourceUnavailable(f"free RAM is below {policy.min_free_ram_bytes} bytes")
    if policy.min_free_disk_bytes:
        disk = _probe("free disk space", int, probes.free_disk, Path(root))
        if disk < policy.min_free_disk_bytes:
            raise ResourceUnavailable(f"free disk space is below {policy.min_free_disk_bytes} bytes")
    if policy.max_gpu_utilization is not None:
        utilization = _probe("GPU utilization", int, probes.gpu_utilization)
        if utilization > policy.max_gpu_utilization:
            raise ResourceUnavailable(f"GPU utilization is above {policy.max_gpu_utilization}%")


@contextmanager
def exclusive_job(lock_path, *, root=None):
    """Reserve a stable lock file until the context exits, including on process exit."""
    lock_path = Path(lock_path)
    if root is not None:
        assert_regular_subpath(Path(root), lock_path)
    else:
        for candidate in (lock_path, lock_path.parent):
            if is_link_or_junction(candidate):
                raise ValueError(f"refusing symbolic link or junction: {candidate}")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise ResourceUnavailable(f"another job holds {lock_path.name}") from exc
        yield


@contextmanager
def heavy_job(root, policy=ResourcePolicy(), *, force=False, clock=datetime.now,
              probes=ResourceProbes()):
    """Hold the heavy-job lock across both preflight and work."""
    root = Path(root)
    with exclusive_job(root / policy.lock_file, root=root):
        if not force:
            check_resources(root, policy, clock=clock, probes=probes)
        yield
