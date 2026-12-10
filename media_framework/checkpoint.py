"""Atomic per-episode production checkpoints."""

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .brands import assert_regular_subpath, is_link_or_junction, validate_id

CHECKPOINT_DIR = Path(__file__).resolve().parents[1] / "checkpoints"


def _checkpoint_path(episode, directory=None):
    if not isinstance(episode, str):
        raise ValueError("checkpoint key must be an episode or brand/episode")
    parts = episode.split("/")
    if len(parts) > 2:
        raise ValueError("checkpoint key must be an episode or brand/episode")
    for part in parts:
        validate_id(part)
    root = Path(directory) if directory is not None else CHECKPOINT_DIR
    path = root.joinpath(*parts[:-1], f"{parts[-1]}.json")
    assert_regular_subpath(root, path)
    return path


@contextmanager
def _locked(path):
    # Lock a stable file since the JSON itself is replaced on every write.
    lock_path = path.with_suffix(".lock")
    if is_link_or_junction(path.parent) or is_link_or_junction(path) or is_link_or_junction(lock_path):
        raise ValueError(f"refusing symbolic link or junction near checkpoint: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write(path, state):
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as handle:
            temp_path = Path(handle.name)
            json.dump(state, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def mark_done(episode, stage, outputs, *, directory=None):
    """Record the paths produced by a completed stage."""
    path = _checkpoint_path(episode, directory)
    if isinstance(outputs, (str, os.PathLike)):
        outputs = [outputs]
    recorded = [Path(os.path.relpath(output, path.parent)).as_posix() for output in outputs]
    with _locked(path):
        state = _read(path)
        state[stage] = recorded
        _write(path, state)


def is_done(episode, stage, *, directory=None):
    """Return whether the stage was recorded and all its outputs still exist."""
    path = _checkpoint_path(episode, directory)
    if not path.exists():
        return False
    with _locked(path):
        outputs = _read(path).get(stage)
        return outputs is not None and all((path.parent / output).exists() for output in outputs)


def reset(episode, stage, *, directory=None):
    """Remove one or more stages from the checkpoint in one update."""
    path = _checkpoint_path(episode, directory)
    if not path.exists():
        return
    with _locked(path):
        state = _read(path)
        stages = (stage,) if isinstance(stage, str) else stage
        remaining = {name: outputs for name, outputs in state.items() if name not in stages}
        if remaining != state:
            _write(path, remaining)
