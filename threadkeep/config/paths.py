"""Runtime path helpers derived from the active config context."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from threadkeep.utils.helpers import ensure_dir

_LEGACY_DATA_ROOT_NAME = ".nanobot"


def resolve_data_root() -> Path:
    """解析实例数据根目录（`~/.threadkeep`），兼容旧的 `~/.nanobot`。

    策略（见 contracts/2026-12-06-contract-threadkeep-rename-mapping.md §2.6）：
    - 新目录存在或两者都不存在 → 用 `~/.threadkeep`（不自动搬数据）。
    - 只有旧目录存在 → **只读回退**：返回旧目录并打印一次告警，
      同时给出显式迁移命令，绝不静默复制/删除真实数据。
    """
    home = Path.home()
    new_root = home / ".threadkeep"
    legacy_root = home / _LEGACY_DATA_ROOT_NAME
    if new_root.exists() or not legacy_root.exists():
        return new_root
    # 只有旧目录：只读回退，用户手动迁移后才切到新名
    if os.environ.get("THREADKEEP_SILENCE_LEGACY_WARNING") != "1":
        try:
            from loguru import logger

            logger.warning(
                "检测到旧数据目录 {}，已临时沿用；建议执行 "
                "`mv {} {}` 迁移到新目录（迁移前请先停止网关）",
                legacy_root,
                legacy_root,
                new_root,
            )
        except Exception:
            pass
    return legacy_root


def migrate_legacy_data_root(*, dry_run: bool = False) -> str:
    """把 `~/.nanobot` 迁移到 `~/.threadkeep`（显式调用，不自动执行）。

    返回便于展示的中文结果字符串。跨设备或权限失败时退化为 copytree 并保留旧目录。
    """
    home = Path.home()
    new_root = home / ".threadkeep"
    legacy_root = home / _LEGACY_DATA_ROOT_NAME
    if not legacy_root.exists():
        return "没有找到旧数据目录 ~/.nanobot，无需迁移"
    if new_root.exists():
        return "新数据目录 ~/.threadkeep 已存在，跳过迁移"
    if dry_run:
        return f"将把 {legacy_root} 迁移到 {new_root}（未实际执行）"
    try:
        os.rename(legacy_root, new_root)
        return f"已迁移 {legacy_root} → {new_root}"
    except OSError:
        shutil.copytree(legacy_root, new_root)
        return f"已复制 {legacy_root} → {new_root}（旧目录保留，确认无误后可手动删除）"


def get_config_path() -> Path:
    """Get the configuration file path (lazy import to break circular dependency).

    Delegates to ``threadkeep.config.loader.get_config_path`` at call time so
    that importing this module never triggers a circular import during startup.
    """
    from threadkeep.config.loader import get_config_path as _loader_get_config_path
    return _loader_get_config_path()


def get_data_dir() -> Path:
    """Return the instance-level runtime data directory."""
    return ensure_dir(get_config_path().parent)


def get_runtime_subdir(name: str) -> Path:
    """Return a named runtime subdirectory under the instance data dir."""
    return ensure_dir(get_data_dir() / name)


def get_media_dir(channel: str | None = None) -> Path:
    """Return the media directory, optionally namespaced per channel."""
    base = get_runtime_subdir("media")
    return ensure_dir(base / channel) if channel else base


def get_cron_dir() -> Path:
    """Return the cron storage directory."""
    return get_runtime_subdir("cron")


def get_logs_dir() -> Path:
    """Return the logs directory."""
    return get_runtime_subdir("logs")


def get_webui_dir() -> Path:
    """Return the directory for WebUI-only persisted display threads (JSON)."""
    return get_runtime_subdir("webui")


def get_workspace_path(workspace: str | Path | None = None) -> Path:
    """Resolve and ensure the agent workspace path."""
    path = Path(workspace).expanduser() if workspace else resolve_data_root() / "workspace"
    return ensure_dir(path)


def get_writing_dir(workspace: str | Path | None = None) -> Path:
    """Threadkeep写作域的数据目录（文章 SQLite 状态）。

    与 memory 的 ``<workspace>/memory/state.db`` 并列；**不在此处建目录**——
    目录由 ``WritingDatabase`` 在真正要写库时创建，避免任何只做路径推导的读取
    调用都留下空的 ``writing/`` 目录。
    """
    return get_workspace_path(workspace) / "writing"


def get_teams_dir(workspace: str | Path | None = None) -> Path:
    """Agent Team 域的数据目录（``<agent-workspace>/teams``）。

    与 ``get_writing_dir`` 同样的读取口径：**不在此处建目录**——目录与 ``state.db``
    由 Team 存储层（WU-02）在真正要写时创建，因此只读调用（列表、读历史、配置校验）
    不会在只读工作空间里留下空的 ``teams/``。同理这里不调用 ``get_workspace_path``
    （它会 ``ensure_dir``），默认工作空间只按同一路径推导并 ``resolve``。
    """
    base = Path(workspace).expanduser() if workspace else resolve_data_root() / "workspace"
    return base.resolve(strict=False) / "teams"


def get_knowledge_dir() -> Path:
    """知识中心域的数据目录（``<instance data dir>/knowledge``）。

    与 ``get_teams_dir`` 同口径：**不在此处建目录**——``state.db``、``chromadb/``、
    ``uploads/`` 由知识存储层在真正写入时创建，因此只读路径推导（列表、校验、
    状态查询）不会留下空的 ``knowledge/``。也**不能**写成
    ``get_runtime_subdir("knowledge")``，后者内部调用 ``ensure_dir``。
    """
    return get_data_dir() / "knowledge"


def is_default_workspace(workspace: str | Path | None) -> bool:
    """Return whether a workspace resolves to Threadkeep's default workspace path."""
    current = Path(workspace).expanduser() if workspace is not None else resolve_data_root() / "workspace"
    default = resolve_data_root() / "workspace"
    return current.resolve(strict=False) == default.resolve(strict=False)


def get_cli_history_path() -> Path:
    """Return the shared CLI history file path."""
    return resolve_data_root() / "history" / "cli_history"


def get_legacy_sessions_dir() -> Path:
    """Return the legacy global session directory used for migration fallback."""
    return resolve_data_root() / "sessions"
