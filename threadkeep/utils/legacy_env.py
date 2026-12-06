"""遗留品牌环境变量的启动期归一（NANOBOT_* → THREADKEEP_*）。

背景见 `contracts/2026-12-06-contract-threadkeep-rename-mapping.md` §2.7：
仓内 `os.environ` 读取点约 60 处、无中心访问器，逐点加 fallback 不现实。
所以在进程入口做一次单向归一：凡设置了 `NANOBOT_X` 且未设置 `THREADKEEP_X`，
就把值复制到新名，并在新名上继续走原有读取点。

typer 的 `_NANOBOT_COMPLETE` 是补全脚本约定名，**不在**归一范围内。
"""

from __future__ import annotations

import os

_LEGACY_PREFIX = "NANOBOT_"
_NEW_PREFIX = "THREADKEEP_"

# typer / shell 补全约定名，不能归一改名（改了会破坏补全）
_EXCLUDE = {"_NANOBOT_COMPLETE"}


def normalize_legacy_env() -> list[str]:
    """把遗留 `NANOBOT_*` 映射为 `THREADKEEP_*`，返回命中的旧变量名。

    只在「新名未设置、旧名已设置」时复制，避免覆盖用户显式配置的新名。
    幂等：多次调用结果一致。
    """
    hit: list[str] = []
    for key, value in list(os.environ.items()):
        if key in _EXCLUDE or not key.startswith(_LEGACY_PREFIX):
            continue
        new_key = _NEW_PREFIX + key[len(_LEGACY_PREFIX) :]
        if new_key not in os.environ:
            os.environ[new_key] = value
            hit.append(key)
    if hit:
        _warn(hit)
    return hit


def _warn(hit: list[str]) -> None:
    try:
        from loguru import logger

        preview = ", ".join(hit[:5]) + (" …" if len(hit) > 5 else "")
        logger.warning(
            "检测到遗留环境变量 {} —— 已自动映射到 THREADKEEP_ 前缀，请尽快改用新名",
            preview,
        )
    except Exception:  # 日志系统未初始化时静默
        pass
