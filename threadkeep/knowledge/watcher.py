"""源文件漂移扫描：找出「磁盘上的文件已经和索引对不上」的文档。

只做一件事：**发现**。发现之后交给 `KnowledgeService.reindex_document`，
真正的重嵌入仍然走既有 worker 队列——扫描器不碰抽取、不碰 embedding、
不碰向量库，出问题也只是「没扫到」，不会把索引写坏。

三级过滤，便宜的先跑：
1. `st_mtime_ns` + `st_size`（一次 stat，纳秒级）——任一不同才算「可疑」；
2. `sha256` 流式摘要（要读全文）——只有可疑文件才付这个代价；
3. 摘要与库里 `file_hash` 不同才算真漂移。

为什么不用 watchdog / ReadDirectoryChangesW：Windows 上深目录会漏事件、网络盘与
WSL 挂载收不到、编辑器原子保存会拆成「删 + 建」两个事件还要防抖。轮询的性能上限
由磁盘 IO 决定（几百篇文档全量 stat 是毫秒级），换来的是「一定扫得到」。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from threadkeep.knowledge.files import hash_file
from threadkeep.knowledge.models import Document
from threadkeep.knowledge.repository import KnowledgeRepository

#: 只有这些状态的文档才看源文件：pending/processing 已经要重跑了，failed 由重试管。
_WATCHED_STATUSES = frozenset({"ready"})


@dataclass(slots=True)
class DriftReport:
    """一轮扫描的结果；`changed` 是真正内容变了的文档 id。"""

    scanned: int = 0
    changed: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    errors: int = 0
    #: 索引版本落后、需要整篇重嵌入的文档 id（迁移用，与 changed 分开计）。
    stale: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.changed and not self.missing and not self.errors and not self.stale


def _stat_signature(path: Path) -> tuple[int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def scan_document(document: Document) -> str | None:
    """返回 `None`（一致）/ `"changed"` / `"missing"`；stat 不可读视为缺失。

    `source_mtime_ns` 为 0（早期数据或迁移前写入）时不做提前退出，直接比哈希。
    """
    source_path = document.source_path
    if not source_path:
        return "missing"
    path = Path(source_path)
    signature = _stat_signature(path)
    if signature is None:
        return "missing"
    mtime_ns, size = signature
    # source_mtime_ns/file_size 在库里有默认 0，旧数据可能没写：0 视为「未知」，
    # 不做提前退出，一律走一次哈希确认。
    fast_says_same = (
        document.source_mtime_ns > 0
        and document.source_mtime_ns == mtime_ns
        and document.file_size == size
    )
    if fast_says_same:
        return None
    try:
        digest, hashed_size = hash_file(path)
    except OSError:
        return "missing"
    if digest == document.file_hash and document.file_size == hashed_size:
        # 内容没变、只是被 touch 或换了 mtime：回写指纹即可，不必重嵌入。
        return "unchanged"
    return "changed"


class DriftScanner:
    """把「扫一遍」封装成可被 service 调度的同步单元（在线程里跑）。"""

    def __init__(
        self,
        repo: KnowledgeRepository,
        *,
        interval: float = 60.0,
        enabled: bool = True,
        index_version: str = "",
    ) -> None:
        if interval <= 0:
            raise ValueError("interval must be positive")
        self._repo = repo
        self._interval = interval
        self._enabled = enabled
        self._index_version = index_version
        self._last_run_at: float = 0.0

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def interval(self) -> float:
        return self._interval

    @property
    def last_run_at(self) -> float:
        return self._last_run_at

    def scan(
        self, *, limit: int = 10_000, touch_only_ok: bool = True
    ) -> DriftReport:
        """扫一遍所有 `ready` 文档；内容变了的进 `changed`，指纹变了的就地回写。"""
        report = DriftReport()
        if not self._enabled:
            return report
        documents = self._repo.list_documents(
            status="ready", limit=limit
        )
        for document in documents:
            if document.parse_status not in _WATCHED_STATUSES:
                continue
            report.scanned += 1
            try:
                verdict = scan_document(document)
            except Exception:  # noqa: BLE001 - 单篇失败不该中断整轮扫描
                report.errors += 1
                logger.exception("knowledge drift scan failed: doc={}", document.id)
                continue
            if verdict == "missing":
                # 源文件不见了不代表要删索引：只登记，由调用方决定怎么提示。
                report.missing.append(document.id)
            elif verdict == "changed":
                report.changed.append(document.id)
            elif verdict == "unchanged" and touch_only_ok:
                self._refresh_fingerprint(document)
        if self._index_version:
            # 索引算法规格变了：块级复用键跟着失效，必须整篇重嵌入。
            report.stale = self._repo.list_stale_ready_ids(
                index_version=self._index_version, limit=limit
            )
        self._last_run_at = time.monotonic()
        return report

    def _refresh_fingerprint(self, document: Document) -> None:
        """内容没变但 mtime/size 变了：只回写指纹，避免每轮都重新哈希。"""
        path = Path(document.source_path or "")
        signature = _stat_signature(path)
        if signature is None:
            return
        mtime_ns, _size = signature
        try:
            self._repo.update_source_fingerprint(document.id, source_mtime_ns=mtime_ns)
        except Exception:  # noqa: BLE001 - 指纹只是加速，写不进去不影响正确性
            logger.debug("knowledge fingerprint refresh failed: doc={}", document.id)
