"""环境变量旧名兼容归一（品牌改名 nanobot → threadkeep）。

背景见 contracts/2026-12-06-contract-threadkeep-rename-mapping.md §2.7：
环境变量前缀统一 ``NANOBOT_`` → ``THREADKEEP_``。仓内无中心访问器，读取点直接读
``THREADKEEP_*`` 字符串字面量。为兼容升级用户的旧环境，启动期扫描 ``os.environ``，
凡 ``NANOBOT_*`` 且未显式设置对应 ``THREADKEEP_*`` 者复制到新名，并打一次
deprecation warning。

``NANOBOT_HOME`` 等数据根目录变量不在此归一：``threadkeep.config.paths.resolve_data_root``
自己会读旧名，避免重复处理。
"""

from __future__ import annotations

import logging
import os

_LEGACY_PREFIX = "NANOBOT_"
_NEW_PREFIX = "THREADKEEP_"

# 数据根目录变量由 resolve_data_root 自行兼容读取，不在归一范围内
_SKIP = {"NANOBOT_HOME"}

_normalized = False


def normalize_legacy_env() -> None:
    """把未设置对应新名的 ``NANOBOT_*`` 环境变量复制为 ``THREADKEEP_*``。"""
    global _normalized
    if _normalized:
        return
    _normalized = True

    migrated: list[str] = []
    for key, value in list(os.environ.items()):
        if not key.startswith(_LEGACY_PREFIX):
            continue
        if key in _SKIP:
            continue
        new_key = _NEW_PREFIX + key[len(_LEGACY_PREFIX):]
        if new_key in os.environ:
            continue
        os.environ[new_key] = value
        migrated.append(key)

    if migrated:
        logging.getLogger(__name__).warning(
            "检测到旧环境变量 %s，已自动映射为新名 THREADKEEP_*；"
            "请更新配置改用 THREADKEEP_ 前缀（旧名将在下个大版本移除）。",
            ", ".join(sorted(migrated)),
        )
