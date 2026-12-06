"""Backend source watcher for `threadkeep webui --dev`.

Watches ``threadkeep/**/*.py`` for stable changes and invokes a callback so the
launcher can gracefully restart the background gateway. This is the A-layer
"save-and-restart" experience: no in-process hot swapping of asyncio state.

Design notes (see spec §3/§4):
- Only ``.py`` files under the ``threadkeep/`` package are watched; ``__pycache__``
  and ``*.pyc`` are ignored.
- Changes are debounced so a single editor save fires exactly one reload.
- ``awatch`` is injectable for tests.
- Exiting is cooperative through ``stop_event``.

Threading note: the ``threadkeep webui`` CLI entry is a synchronous Typer command
whose blocking attach loop (``time.sleep``) runs with **no** running asyncio loop
in the main thread. ``asyncio.ensure_future`` there would raise ``RuntimeError``.
So the watcher runs in a dedicated daemon thread that owns its own event loop via
``asyncio.run``; the main thread stops it through a ``threading.Event``.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from loguru import logger  # pyright: ignore[reportUnknownVariableType]  # noqa: E402
from watchfiles import awatch  # pyright: ignore[reportUnknownVariableType]

_DEFAULT_DEBOUNCE_S = 0.6
_DEBOUNCE_ENV = "THREADKEEP_DEV_RELOAD_DEBOUNCE"

# A change batch as yielded by watchfiles: set[tuple[Change, str]].
ChangeBatch = set[tuple[Any, str]]


def _resolve_debounce(default: float) -> float:
    """Return the configured debounce window in seconds.

    ``THREADKEEP_DEV_RELOAD_DEBOUNCE`` overrides ``default`` when it parses as a
    non-negative float; otherwise the default is kept.
    """
    raw = os.environ.get(_DEBOUNCE_ENV)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _is_watched_path(root: Path, changed_path: str) -> bool:
    """Return ``True`` when ``changed_path`` is a ``.py`` file under ``root``."""
    path = Path(changed_path)
    try:
        rel = path.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError:
        return False
    if "__pycache__" in rel.parts:
        return False
    if path.suffix != ".py":
        return False
    return True


def _relative_changes(root: Path, changed_paths: set[str]) -> set[str]:
    """Map absolute change paths to de-duplicated paths relative to ``root``."""
    root_resolved = root.resolve(strict=False)
    rels: set[str] = set()
    for raw in changed_paths:
        path = Path(raw).resolve(strict=False)
        try:
            rel = path.relative_to(root_resolved)
        except ValueError:
            continue
        rels.add(rel.as_posix())
    return rels


async def _next_or_stop(
    iterator: AsyncIterator[ChangeBatch],
    stop_event: asyncio.Event,
) -> ChangeBatch | None:
    """Await the next batch unless ``stop_event`` fires first (returns ``None``).

    Cancels only the pending ``__anext__`` future when stopping, never the
    ``stop_event.wait`` future, so a caller loop can exit cleanly.
    """
    next_task = asyncio.ensure_future(iterator.__anext__())
    stop_task = asyncio.ensure_future(stop_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {next_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        stop_task.cancel()
        if not next_task.done():
            next_task.cancel()
            try:
                await next_task
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
    if stop_task in done or stop_event.is_set():
        if next_task.done() and not next_task.cancelled() and next_task.exception() is None:
            return next_task.result()
        return None
    return next_task.result()


async def watch_backend_sources(
    root: Path,
    on_reload: Callable[[set[str]], None],
    *,
    debounce_s: float = _DEFAULT_DEBOUNCE_S,
    stop_event: asyncio.Event | None = None,
    awatch: Callable[..., AsyncIterator[ChangeBatch]] = awatch,
) -> None:
    """Watch ``root`` for stable ``.py`` changes and call ``on_reload``.

    ``on_reload`` receives the set of changed paths relative to ``root``. Returns
    when ``stop_event`` is set.

    Debounce strategy (robust against cancelled ``__anext__``): after the first
    batch, ``await asyncio.sleep(debounce)`` then another ``awatch`` iteration is
    folded in if it is already available — a single editor save (which may emit
    several write events) collapses into exactly one ``on_reload``.
    """
    debounce = _resolve_debounce(debounce_s)
    root = root.resolve(strict=False)
    stop = stop_event if stop_event is not None else asyncio.Event()

    def _filter(_change: Any, changed_path: str) -> bool:
        return _is_watched_path(root, changed_path)

    def _collect(batch: ChangeBatch, sink: set[str]) -> None:
        sink.update(path for _change, path in batch if _filter(_change, path))

    logger.info("后端源码热重启监听已启动：{}", root)
    iterator = awatch(root, watch_filter=_filter, recursive=True).__aiter__()
    try:
        while not stop.is_set():
            try:
                batch = await _next_or_stop(iterator, stop)
            except StopAsyncIteration:
                break
            if batch is None:
                break
            pending: set[str] = set()
            _collect(batch, pending)
            # Wait out the debounce window so trailing write events from the same
            # save coalesce, then drain whatever else already landed (drain window
            # is short: if nothing is queued within it, we fire immediately).
            await _sleep_or_stop(debounce, stop)
            if stop.is_set():
                break
            await _drain_extra(iterator, pending, stop, _collect)
            relpaths = _relative_changes(root, pending)
            if not relpaths:
                continue
            logger.info("检测到后端变更：{} 个文件，准备重启 gateway", len(relpaths))
            on_reload(relpaths)
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()
        logger.debug("后端源码热重启监听已退出")


async def _sleep_or_stop(seconds: float, stop_event: asyncio.Event) -> None:
    """Sleep for ``seconds`` but wake early if ``stop_event`` is set."""
    if seconds <= 0:
        return
    try:
        await asyncio.wait_for(stop_event.wait(), seconds)
    except (TimeoutError, asyncio.TimeoutError):
        pass


# Short window used to pull in trailing events that belong to the same save.
_DRAIN_WINDOW_S = 0.15


async def _drain_extra(
    iterator: AsyncIterator[ChangeBatch],
    pending: set[str],
    stop_event: asyncio.Event,
    collect: Callable[[ChangeBatch, set[str]], None],
) -> None:
    """Fold any already-queued extra batches into ``pending`` after debounce.

    Uses a short timeout per attempt. ``watchfiles`` yields from an internal
    queue, so a cancelled ``__anext__`` is resumed cleanly on the next call; we
    only ever cancel while draining and never leave the generator un-iterated.
    """
    while not stop_event.is_set():
        try:
            extra = await asyncio.wait_for(iterator.__anext__(), _DRAIN_WINDOW_S)
        except (TimeoutError, asyncio.TimeoutError):
            return
        except StopAsyncIteration:
            return
        if extra:
            collect(extra, pending)


class BackendReloadHandle:
    """Handle to a running backend-reload watcher thread."""

    def __init__(self, stop_event: threading.Event, thread: threading.Thread) -> None:
        self._stop_event = stop_event
        self._thread = thread

    def stop(self, timeout: float = 2.0) -> None:
        """Signal the watcher thread to stop and join it briefly."""
        self._stop_event.set()
        self._thread.join(timeout=timeout)

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()


def start_backend_reload_thread(
    root: Path,
    on_reload_sync: Callable[[set[str]], None],
    *,
    debounce_s: float = _DEFAULT_DEBOUNCE_S,
    awatch: Callable[..., AsyncIterator[ChangeBatch]] = awatch,
    name: str = "threadkeep-dev-reload",
) -> BackendReloadHandle:
    """Run :func:`watch_backend_sources` in a dedicated daemon thread.

    This is safe to call from a *synchronous* caller (e.g. a Typer command with no
    running event loop): the thread creates and owns its own loop via
    ``asyncio.run``. ``on_reload_sync`` is invoked from that thread's loop.
    """
    stop_event = threading.Event()

    async def _run() -> None:
        async_stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def _mirror_stop() -> None:
            async_stop.set()

        # Bridge the thread-safe Event into the loop's Event without blocking.
        watcher = threading.Thread(
            target=lambda: _wait_threading(stop_event, loop, _mirror_stop),
            name=f"{name}-stop-bridge",
            daemon=True,
        )
        watcher.start()
        try:
            await watch_backend_sources(
                root,
                on_reload_sync,
                debounce_s=debounce_s,
                stop_event=async_stop,
                awatch=awatch,
            )
        finally:
            async_stop.set()

    thread = threading.Thread(
        target=lambda: asyncio.run(_run()),
        name=name,
        daemon=True,
    )
    thread.start()
    return BackendReloadHandle(stop_event, thread)


def _wait_threading(
    stop_event: threading.Event,
    loop: asyncio.AbstractEventLoop,
    on_set: Callable[[], None],
) -> None:
    """Blocking wait on a ``threading.Event`` then notify ``on_set`` on ``loop``."""
    stop_event.wait()
    try:
        loop.call_soon_threadsafe(on_set)
    except RuntimeError:
        # Loop already closed; nothing to wake.
        pass
