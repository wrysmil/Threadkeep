"""Runtime path helpers derived from the active config context."""

from __future__ import annotations

import os
from pathlib import Path

from threadkeep.utils.helpers import ensure_dir

# 品牌改名：nanobot → threadkeep。旧数据根目录名，仅作兼容回退。
_LEGACY_DATA_ROOT_NAME = ".nanobot"
_NEW_DATA_ROOT_NAME = ".threadkeep"

_warned_legacy_root = False


def resolve_data_root() -> Path:
    """解析实例数据根目录（``~/.threadkeep``），兼容旧的 ``~/.nanobot``。

    策略（见 contracts/2026-12-06-contract-threadkeep-rename-mapping.md §2.6）：
    - 新目录存在或两者都不存在 → 用 ``~/.threadkeep``（不自动搬数据）。
    - 仅旧目录存在 → **只读回退**到 ``~/.nanobot`` 并打一次告警。
    - 环境变量 ``THREADKEEP_HOME``（兼容旧 ``NANOBOT_HOME``）显式指定时优先。
    """
    global _warned_legacy_root

    override = os.environ.get("THREADKEEP_HOME") or os.environ.get("NANOBOT_HOME")
    if override:
        return Path(override).expanduser()

    home = Path.home()
    new_root = home / _NEW_DATA_ROOT_NAME
    legacy_root = home / _LEGACY_DATA_ROOT_NAME

    if new_root.exists() or not legacy_root.exists():
        return new_root

    if not _warned_legacy_root:
        import logging

        logging.getLogger(__name__).warning(
            "检测到旧数据目录 %s，新目录 %s 不存在，正在只读回退到旧目录；"
            "如需迁移，请显式执行数据迁移命令。",
            legacy_root,
            new_root,
        )
        _warned_legacy_root = True
    return legacy_root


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
