"""Tests for the backend hot-reload source watcher."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from threadkeep.cli import dev_reload
from threadkeep.cli.dev_reload import (
    _is_watched_path,
    _relative_changes,
    start_backend_reload_thread,
    watch_backend_sources,
)


def test_is_watched_path_accepts_py_under_threadkeep(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    assert _is_watched_path(root, str(root / "agent" / "loop.py")) is True


def test_is_watched_path_rejects_non_py(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    assert _is_watched_path(root, str(root / "README.md")) is False


def test_is_watched_path_rejects_pycache(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    assert _is_watched_path(root, str(root / "__pycache__" / "loop.cpython-311.pyc")) is False


def test_is_watched_path_rejects_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    other = tmp_path / "tests" / "test_x.py"
    assert _is_watched_path(root, str(other)) is False


def test_relative_changes_dedups_and_relativizes(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    changes = {str(root / "a.py"), str(root / "a.py"), str(root / "b" / "c.py")}
    rels = _relative_changes(root, changes)
    assert rels == {"a.py", "b/c.py"}


class _QueueAwatch:
    """Thread-safe queue-backed fake mimicking watchfiles' async-generator behavior.

    Real ``awatch`` yields batches sourced from an internal queue; cancelling a
    pending ``__anext__`` then resuming it is safe. This fake reproduces that and
    is safe to ``push`` from a different thread than the one running the loop.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[set[tuple[object, str]]] = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None

    def push(self, batch: set[tuple[object, str]]) -> None:
        loop = self._loop
        if loop is None:
            self._queue.put_nowait(batch)
            return
        try:
            if asyncio.get_running_loop() is loop:
                self._queue.put_nowait(batch)
                return
        except RuntimeError:
            pass
        loop.call_soon_threadsafe(self._queue.put_nowait, batch)

    def __call__(self, *args: object, **kwargs: object):
        return self._gen()

    async def _gen(self):
        self._loop = asyncio.get_running_loop()
        while True:
            batch = await self._queue.get()
            yield batch


async def test_watch_calls_on_reload_after_debounce(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    received: list[set[str]] = []

    fake = _QueueAwatch()
    task = asyncio.create_task(
        watch_backend_sources(
            root,
            lambda changed: received.append(changed),
            debounce_s=0.05,
            stop_event=stop,
            awatch=fake,  # type: ignore[arg-type]
        )
    )
    await asyncio.sleep(0.01)
    fake.push({("modified", str(root / "x.py")), ("modified", str(root / "y.py"))})
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert received == [{"x.py", "y.py"}]


async def test_watch_filters_non_py(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    received: list[set[str]] = []

    fake = _QueueAwatch()
    task = asyncio.create_task(
        watch_backend_sources(
            root,
            lambda changed: received.append(changed),
            debounce_s=0.05,
            stop_event=stop,
            awatch=fake,  # type: ignore[arg-type]
        )
    )
    await asyncio.sleep(0.01)
    fake.push(
        {
            ("modified", str(root / "a.py")),
            ("modified", str(root / "notes.md")),
            ("modified", str(root / "pkg" / "__pycache__" / "a.pyc")),
        }
    )
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert received == [{"a.py"}]


async def test_watch_debounces_rapid_saves_into_one_reload(tmp_path: Path) -> None:
    """Two batches arriving within the debounce window collapse to one reload."""
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    received: list[set[str]] = []

    fake = _QueueAwatch()
    task = asyncio.create_task(
        watch_backend_sources(
            root,
            lambda changed: received.append(changed),
            debounce_s=0.3,
            stop_event=stop,
            awatch=fake,  # type: ignore[arg-type]
        )
    )
    await asyncio.sleep(0.01)
    fake.push({("modified", str(root / "a.py"))})
    await asyncio.sleep(0.02)  # within debounce window
    fake.push({("modified", str(root / "b.py"))})
    await asyncio.sleep(0.6)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert len(received) == 1
    assert received[0] == {"a.py", "b.py"}


async def test_stop_event_exits_watch(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    stop.set()  # already set before start

    fake = _QueueAwatch()
    await asyncio.wait_for(
        watch_backend_sources(
            root,
            lambda changed: None,
            debounce_s=0.05,
            stop_event=stop,
            awatch=fake,  # type: ignore[arg-type]
        ),
        timeout=2,
    )


def test_debounce_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADKEEP_DEV_RELOAD_DEBOUNCE", "1.25")
    assert dev_reload._resolve_debounce(0.6) == 1.25
    monkeypatch.setenv("THREADKEEP_DEV_RELOAD_DEBOUNCE", "not-a-number")
    assert dev_reload._resolve_debounce(0.6) == 0.6


# --- Thread / loop boundary tests (synchronous caller, no running loop) ---


def test_start_thread_from_sync_context_no_running_loop(tmp_path: Path) -> None:
    """A synchronous caller (no event loop) must not raise RuntimeError."""
    root = tmp_path / "threadkeep"
    root.mkdir()
    (root / "x.py").write_text("x = 1\n")
    received: list[set[str]] = []

    fake = _QueueAwatch()
    # Schedule a batch from a helper thread once the watcher loop is running.
    def _feeder() -> None:
        time.sleep(0.2)
        fake.push({("modified", str(root / "x.py"))})

    threading.Thread(target=_feeder, daemon=True).start()

    handle = start_backend_reload_thread(
        root,
        lambda changed: received.append(changed),
        debounce_s=0.1,
        awatch=fake,  # type: ignore[arg-type]
    )
    try:
        assert handle.alive is True
        # Wait for the reload to be observed.
        deadline = time.time() + 3
        while not received and time.time() < deadline:
            time.sleep(0.02)
    finally:
        handle.stop(timeout=2)

    assert received, "watcher thread did not deliver a reload"
    assert received[0] == {"x.py"}
    assert handle.alive is False, "watcher thread did not stop cleanly"


def test_start_thread_stops_when_idle(tmp_path: Path) -> None:
    """stop() must terminate an idle watcher thread promptly."""
    root = tmp_path / "threadkeep"
    root.mkdir()
    fake = _QueueAwatch()
    handle = start_backend_reload_thread(
        root,
        lambda changed: None,
        debounce_s=0.1,
        awatch=fake,  # type: ignore[arg-type]
    )
    assert handle.alive is True
    handle.stop(timeout=2)
    assert handle.alive is False
