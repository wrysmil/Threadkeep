"""Tests for the backend hot-reload source watcher."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from threadkeep.cli import dev_reload
from threadkeep.cli.dev_reload import (
    _is_watched_path,
    _relative_changes,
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


class _FakeAwatch:
    """Injectable fake for watchfiles.awatch yielding scripted batches."""

    def __init__(self, batches: list[set[tuple[object, str]]], *, stop: asyncio.Event):
        self._batches = list(batches)
        self._stop = stop
        self.calls = 0

    def __call__(self, *args: object, **kwargs: object):
        self.calls += 1
        return self._gen()

    async def _gen(self):
        for batch in self._batches:
            if self._stop.is_set():
                return
            yield batch
        # Keep the generator alive until the watcher is stopped.
        await self._stop.wait()
        return


async def test_watch_calls_on_reload_after_debounce(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    received: list[set[str]] = []

    def on_reload(changed: set[str]) -> None:
        received.append(changed)

    fake = _FakeAwatch(
        [{("modified", str(root / "x.py")), ("modified", str(root / "y.py"))}],
        stop=stop,
    )

    task = asyncio.create_task(
        watch_backend_sources(
            root,
            on_reload,
            debounce_s=0.05,
            stop_event=stop,
            awatch=fake,  # type: ignore[arg-type]
        )
    )
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert received == [{"x.py", "y.py"}]


async def test_watch_filters_non_py(tmp_path: Path) -> None:
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    received: list[set[str]] = []

    fake = _FakeAwatch(
        [
            {
                ("modified", str(root / "a.py")),
                ("modified", str(root / "notes.md")),
                ("modified", str(root / "pkg" / "__pycache__" / "a.pyc")),
            }
        ],
        stop=stop,
    )

    task = asyncio.create_task(
        watch_backend_sources(
            root,
            lambda changed: received.append(changed),
            debounce_s=0.05,
            stop_event=stop,
            awatch=fake,  # type: ignore[arg-type]
        )
    )
    await asyncio.sleep(0.2)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert received == [{"a.py"}]


async def test_watch_debounces_rapid_saves_into_one_reload(tmp_path: Path) -> None:
    """Two batches arriving within the debounce window collapse to one reload."""
    root = tmp_path / "threadkeep"
    root.mkdir()
    stop = asyncio.Event()
    received: list[set[str]] = []

    async def fake_awatch(*args: object, **kwargs: object):
        # Two rapid batches, well within the 0.3s debounce window.
        yield {("modified", str(root / "a.py"))}
        await asyncio.sleep(0.02)
        yield {("modified", str(root / "b.py"))}
        await stop.wait()

    task = asyncio.create_task(
        watch_backend_sources(
            root,
            lambda changed: received.append(changed),
            debounce_s=0.3,
            stop_event=stop,
            awatch=fake_awatch,  # type: ignore[arg-type]
        )
    )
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

    async def fake_awatch(*args: object, **kwargs: object):
        await asyncio.sleep(10)
        yield set()

    await asyncio.wait_for(
        watch_backend_sources(
            root,
            lambda changed: None,
            debounce_s=0.05,
            stop_event=stop,
            awatch=fake_awatch,  # type: ignore[arg-type]
        ),
        timeout=2,
    )


def test_debounce_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THREADKEEP_DEV_RELOAD_DEBOUNCE", "1.25")
    assert dev_reload._resolve_debounce(0.6) == 1.25
    monkeypatch.setenv("THREADKEEP_DEV_RELOAD_DEBOUNCE", "not-a-number")
    assert dev_reload._resolve_debounce(0.6) == 0.6
