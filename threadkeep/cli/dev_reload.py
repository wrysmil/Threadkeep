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
"""

from __future__ import annotations

import asyncio
import os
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
    positive float; otherwise the default is kept.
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


async def _anext_or_stop(
    iterator: AsyncIterator[ChangeBatch],
    stop_event: asyncio.Event,
) -> ChangeBatch | None:
    """Await the next batch unless ``stop_event`` fires first (returns ``None``)."""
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
        # Let a batch that arrived simultaneously still be processed.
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
    """
    debounce = _resolve_debounce(debounce_s)
    root = root.resolve(strict=False)
    stop = stop_event if stop_event is not None else asyncio.Event()

    def _filter(_change: Any, changed_path: str) -> bool:
        return _is_watched_path(root, changed_path)

    logger.info("后端源码热重启监听已启动：{}", root)
    iterator = awatch(root, watch_filter=_filter, recursive=True).__aiter__()
    loop = asyncio.get_running_loop()
    try:
        while not stop.is_set():
            try:
                batch = await _anext_or_stop(iterator, stop)
            except StopAsyncIteration:
                break
            if batch is None:
                break
            pending: set[str] = {path for _change, path in batch if _filter(_change, path)}
            # Debounce: keep absorbing events landing inside the window so a
            # single Ctrl+S (which may emit several writes) collapses to one reload.
            deadline = loop.time() + debounce
            while True:
                if stop.is_set():
                    break
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    more = await asyncio.wait_for(iterator.__anext__(), remaining)
                except (TimeoutError, asyncio.TimeoutError):
                    break
                except StopAsyncIteration:
                    break
                if more:
                    pending.update(path for _change, path in more if _filter(_change, path))
                    deadline = loop.time() + debounce
            if stop.is_set():
                break
            relpaths = _relative_changes(root, pending)
            if not relpaths:
                continue
            logger.info("检测到后端变更：{} 个文件，准备重启 gateway", len(relpaths))
            on_reload(relpaths)
    except asyncio.CancelledError:
        raise
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()
        logger.debug("后端源码热重启监听已退出")
