#!/usr/bin/env python3
"""Threadkeep 全量改名替换脚本（一次性、单写者）。

纪律（见 contracts/2026-12-06-contract-threadkeep-rename-mapping.md）：
1. 先把「不改清单」字面量替换成不可见哨兵，避免被品牌替换误伤。
2. 按大小写敏感顺序替换 nanobot/zhixu/知序 → threadkeep/Threadkeep。
3. 复原哨兵。
4. 只处理 git 跟踪的文本文件；跳过 .git/.venv/node_modules/dist/.ai-runtime-artifacts。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# §4 不改清单：这些字面量必须保持原样，替换前用哨兵保护
PROTECT = [
    # 上游仓库 / 文档
    "HKUDS/nanobot",
    "HKUDS/CLI-Anything",
    "hkuds.github.io",
    "nanobot.wiki",
    # PyPI 发行名（上游发布物）
    "nanobot-ai",
    # 第三方服务自报标识
    'X-OpenRouter-Title": "nanobot"',
    '"x-grok-client-identifier": "nanobot"',
    '"TOKEN_APP_NAME = "nanobot"',
    '"originator": "nanobot"',
    '"referrer": "nanobot"',
    '"User-Agent": "nanobot (python)"',
    'USER_AGENT = "nanobot/0.1"',
    'client_name="nanobot"',
    '_VOLCENGINE_TRAFFIC_TAG = "nanobot"',
    # 上游贡献者署名
    "the nanobot contributors",
]

SENTINEL_OPEN = "\x00PROT\x00"
SENTINEL_CLOSE = "\x00END\x00"

# 大小写敏感替换顺序
REPLACE = [
    ("NANOBOT_", "THREADKEEP_"),
    ("NanoBot", "Threadkeep"),
    ("Nanobot", "Threadkeep"),
    ("nanobot", "threadkeep"),
    ("ZHIXU", "THREADKEEP"),
    ("Zhixu", "Threadkeep"),
    ("zhixu", "threadkeep"),
    ("知序", "Threadkeep"),
]

import os

SKIP_DIRS = {".git", ".venv", "node_modules", "dist", "__pycache__", "test-results", "playwright-report"}


def _rel_of(path: Path) -> Path:
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\x00")
    paths: list[Path] = []
    for rel in out:
        if not rel:
            continue
        # skip 判定用真实相对路径（脚本自身位于 .ai-runtime-artifacts/，不能按路径片段排除整个目录）
        if Path(rel).parts and Path(rel).parts[0] == ".ai-runtime-artifacts":
            continue
        parts = Path(rel).parts
        if any(p in SKIP_DIRS for p in parts):
            continue
        paths.append(ROOT / rel)
    return paths


def is_text(path: Path) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    if b"\x00" in data[:8000]:
        return False
    return True


def main() -> int:
    files = [f for f in tracked_files() if f.is_file() and is_text(f)]
    changed: list[str] = []
    for f in files:
        try:
            original = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        text = original
        # 1. 保护
        for i, lit in enumerate(PROTECT):
            text = text.replace(lit, f"{SENTINEL_OPEN}{i}{SENTINEL_CLOSE}")
        # 2. 替换
        for old, new in REPLACE:
            text = text.replace(old, new)
        # 3. 复原
        for i, lit in enumerate(PROTECT):
            text = text.replace(f"{SENTINEL_OPEN}{i}{SENTINEL_CLOSE}", lit)
        if text != original:
            f.write_text(text, encoding="utf-8")
            changed.append(str(f.relative_to(ROOT)))
    print(f"changed {len(changed)} files")
    for c in changed:
        print("  ", c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
