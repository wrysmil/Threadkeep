"""单文档入库状态机：抽取 → 分块 → 校验 → embedding → 事务写块 → 向量。

契约见 `.ai-runtime-artifacts/specs/2026-11-09-knowledge-storage-spec.md` §10–§12：
- embedding 必须在写事务之外完成，事务里只做「删旧块 → 插新块 → attempt 守卫置 ready」；
- 向量在 SQLite 提交之后 best-effort 写入：成功 `ok`、部分 `partial`、失败 `failed`，
  文档始终 `ready`，关键词路可用；
- 失败路径（源缺失/抽取/分块/校验）不触碰旧块，只把文档置 `failed` + error_code；
- 文档在提交前被删除时静默退出，不回写状态、不记 `failed`。
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from pathlib import Path

from loguru import logger

from threadkeep.knowledge.chunker import (
    DEFAULT_SEPARATORS,
    ChunkDraft,
    KnowledgeChunkError,
    chunk_by_separators,
    chunk_lines,
    validate_chunks,
)
from threadkeep.knowledge.embedding import Embedder, EmbeddingError, EmbeddingUnavailable
from threadkeep.knowledge.extractor import (
    KnowledgeExtractionError,
    KnowledgeUnsupportedType,
    extract_lines,
)
from threadkeep.knowledge.models import Document, KnowledgeBase
from threadkeep.knowledge.questions import (
    DEFAULT_QUESTION_COUNT,
    QuestionGenerationError,
    QuestionGenerator,
    question_id,
    question_search_text,
)
from threadkeep.knowledge.repository import (
    ChunkRecord,
    KnowledgeRepository,
    QuestionRecord,
    StoredChunk,
)
from threadkeep.knowledge.tokenizer import tokenize_index
from threadkeep.knowledge.vector import VectorStore, VectorStoreError

INDEX_VERSION = "norm1:tok2:chunk2"

#: 分词模式 → index_version 的 tok 段。分词行为一变，索引必须重建
#: （建索引与查询必须用同一个分词器，否则 key 对不上，永远零命中）。
#: chunk 段：chunk1 = 位置派生 id，chunk2 = 内容派生 id（块级增量），版本不同即需重建。
_TOKENIZER_VERSION = {
    "jieba": "tok2",
    "unigram_bigram": "tok1",
    "bigram": "tok1",
}


def index_version_for(tokenizer_mode: str = "jieba") -> str:
    """按分词模式生成 index_version。"""
    token = _TOKENIZER_VERSION.get(tokenizer_mode, "tok2")
    return f"norm1:{token}:chunk2"

SOURCE_MISSING = "KNOWLEDGE_SOURCE_MISSING"
UNSUPPORTED_TYPE = "KNOWLEDGE_UNSUPPORTED_TYPE"
EXTRACT_FAILED = "KNOWLEDGE_EXTRACT_FAILED"
EMBEDDING_FAILED = "KNOWLEDGE_EMBEDDING_FAILED"

SOURCE_MISSING_MESSAGE = "源文件不存在：请重新上传或恢复源文件"

DEFAULT_BATCH_SIZE = 64
DEFAULT_LEASE_SECONDS = 600
DEFAULT_LEASE_OWNER = "ingestor"

#: 块级差分一次最多读多少旧块；超过就整体重算（宁可慢，也不能漏）。
_MAX_DIFF_CHUNKS = 200_000

_BLANK_LINE_SUFFIXES = frozenset({".md", ".txt"})
_FOREIGN_KEY_FAILURE = "FOREIGN KEY constraint failed"


def chunk_id_for(doc_id: str, content: str, occurrence: int = 0) -> str:
    """块 id 由「文档 + 内容 + 文档内第几次出现」派生，与块在文件里的位置无关。

    旧算法是 `sha256(f"{doc_id}:{chunk_index}")`：位置派生，中间插一段会让后面
    所有块的 id 位移，块级增量就退化成整篇重写。改成内容派生之后，改一个字只影响
    命中该字的那一块，其余块的 id 不变、向量原样复用。

    三层防线：
    - `doc_id`：跨文档相同内容不碰撞（两份都带同一段免责声明的通用风险）；
    - `content`：块在文件里挪位置不影响身份（核心价值）；
    - `occurrence`：同一份文档里重复出现的内容（模板表格头、重复问答）各占一个 id，
      缺了这层要么主键冲突，要么两段内容挤成一个 id 而静默丢数据。
    """
    key = f"{doc_id}:{content.strip()}"
    if occurrence:
        key = f"{key}:{occurrence}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"chk_{digest[:16]}"


def chunk_ids_for(doc_id: str, drafts: list[ChunkDraft]) -> list[str]:
    """按内容给一批草稿分配 id，重复内容用出现序号区分（每次调用独立计数）。"""
    seen: dict[str, int] = {}
    ids: list[str] = []
    for draft in drafts:
        key = draft.content.strip()
        occurrence = seen.get(key, 0)
        seen[key] = occurrence + 1
        ids.append(chunk_id_for(doc_id, draft.content, occurrence))
    return ids


def content_digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _drafts_from_custom(chunks: list[dict[str, object]]) -> list[ChunkDraft]:
    """把导入前编辑过的分块转成草稿：内容即边界，偏移按内容自身计算。"""
    drafts: list[ChunkDraft] = []
    for chunk in chunks:
        content = str(chunk.get("content") or "").strip()
        if not content:
            continue
        page = chunk.get("page")
        drafts.append(
            ChunkDraft(
                content=content,
                start_offset=0,
                end_offset=len(content),
                heading_path=str(chunk.get("heading_path") or ""),
                page=page if isinstance(page, int) else None,
                locator=str(chunk.get("locator") or ""),
            )
        )
    if not drafts:
        raise KnowledgeChunkError("KNOWLEDGE_CHUNK_INVALID", "custom chunks are empty")
    return drafts


def extract_drafts(
    source: Path,
    *,
    chunk_size: int,
    chunk_overlap: int,
    chunk_mode: str = "smart",
    separators: tuple[str, ...] | None = None,
) -> tuple[list[ChunkDraft], str]:
    """抽取并按指定模式分块，返回 (草稿, 归一化全文)；预览与入库共用。"""
    lines = extract_lines(source)
    text = "\n".join(line.text for line in lines)
    if not text.strip():
        # 扫描件/图片版 PDF 没有文字层，给出可执行的提示，而不是裸的 no chunks produced。
        if source.suffix.lower() == ".pdf":
            raise KnowledgeChunkError(
                "KNOWLEDGE_TEXT_EMPTY",
                "PDF 中没有可提取的文字（多为扫描件或图片版），请先做 OCR，"
                "或改用可复制文字的 PDF",
            )
        raise KnowledgeChunkError(
            "KNOWLEDGE_TEXT_EMPTY",
            "文档中没有可提取的文字内容，请检查文件是否为空或只有图片",
        )
    if chunk_mode == "fixed":
        drafts = _fallback_drafts(text, chunk_size, chunk_overlap)
        validate_chunks(
            drafts,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            text=text,
            allow_small=True,
        )
        return drafts, text
    if chunk_mode == "separator":
        drafts = chunk_by_separators(
            lines,
            separators=separators or DEFAULT_SEPARATORS,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        validate_chunks(
            drafts,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            text=text,
            allow_small=True,
        )
        return drafts, text
    if chunk_mode not in {"smart", "auto"}:
        raise ValueError(f"unknown chunk_mode: {chunk_mode}")
    # smart：始终按结构走；auto：按文件类型在智能与按行之间自动选择。
    mode = (
        "blank_line"
        if chunk_mode == "smart" or source.suffix.lower() in _BLANK_LINE_SUFFIXES
        else "line"
    )
    drafts = chunk_lines(
        lines,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        paragraph_mode=mode,
    )
    validate_chunks(
        drafts,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        text=text,
    )
    return drafts, text


def extract_preview(
    source: Path,
    *,
    chunk_size: int,
    chunk_overlap: int,
    chunk_mode: str = "smart",
    separators: tuple[str, ...] | None = None,
) -> tuple[list[ChunkDraft], str, str | None]:
    """预览专用：切块校验不通过时退回按长度硬切，保证导入页始终有块可看。

    返回 (草稿, 全文, 警告)。只有"压根没有文字"仍然抛错——那种情况给不出有意义的块。
    """
    try:
        drafts, text = extract_drafts(
            source,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            chunk_mode=chunk_mode,
            separators=separators,
        )
        return drafts, text, None
    except KnowledgeChunkError as exc:
        if exc.code == "KNOWLEDGE_TEXT_EMPTY":
            raise
        warning = f"{exc}（已按长度硬切兜底，可调大分块大小后重试）"
    lines = extract_lines(source)
    text = "\n".join(line.text for line in lines)
    return _fallback_drafts(text, chunk_size, chunk_overlap), text, warning


def _fallback_drafts(
    text: str, chunk_size: int, chunk_overlap: int
) -> list[ChunkDraft]:
    """按长度硬切：偏移首尾相接，满足预览与校验的最小不变量。"""
    drafts: list[ChunkDraft] = []
    pos = 0
    total = len(text)
    while pos < total:
        end = min(pos + chunk_size, total)
        block = text[pos:end]
        drafts.append(
            ChunkDraft(
                content=block,
                start_offset=pos,
                end_offset=end,
                heading_path="",
                page=None,
                locator="",
            )
        )
        if end >= total:
            break
        pos = max(pos + 1, end - chunk_overlap)
    return drafts


def extract_and_chunk(
    source: Path, *, chunk_size: int, chunk_overlap: int
) -> list[ChunkDraft]:
    """按入库同一套规则抽取并分块；导入前预览复用，避免两处规则漂移。"""
    drafts, _ = extract_drafts(
        source, chunk_size=chunk_size, chunk_overlap=chunk_overlap
    )
    return drafts


class Ingestor:
    """单文档入库执行器；同步、线程内调用（服务层用 `asyncio.to_thread` 包裹）。"""

    #: 当前索引算法规格；repository 拿它当 `commit_chunks` 的默认版本，迁移检测也用它。
    index_version = INDEX_VERSION

    def __init__(
        self,
        repo: KnowledgeRepository,
        *,
        embedder: Embedder,
        vector_store: VectorStore | None,
        batch_size: int = DEFAULT_BATCH_SIZE,
        lease_owner: str = DEFAULT_LEASE_OWNER,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        tokenizer_mode: str = "jieba",
        identity_resolver: Callable[[KnowledgeBase], tuple[Embedder, VectorStore] | None]
        | None = None,
        question_generator: QuestionGenerator | None = None,
        question_count: int = DEFAULT_QUESTION_COUNT,
        graph_hook: Callable[[str], None] | None = None,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self._repo = repo
        self._embedder = embedder
        self._vector = vector_store
        self._batch_size = batch_size
        self._lease_owner = lease_owner
        self._lease_seconds = lease_seconds
        self._tokenizer_mode = tokenizer_mode
        self._identity_resolver = identity_resolver
        self._question_generator = question_generator
        self._question_count = max(1, question_count)
        self._graph_hook = graph_hook

    def set_graph_hook(self, hook: Callable[[str], None] | None) -> None:
        """服务装配完成后注入图抽取钩子（避免构造期循环引用）。"""
        self._graph_hook = hook

    # ---------- 入口 ----------
    def process_document(self, doc_id: str, attempt: int | None = None) -> None:
        """处理一篇已（或待）认领的文档。

        `attempt` 由调用方传入时假定其已 `claim_document`；省略时本方法自行认领
        （`ready` 文档先转 `pending`，即 reindex 语义）。认领失败/文档已删除均静默返回。
        """
        document = self._repo.get_document(doc_id)
        if document is None:
            return
        if attempt is None:
            if document.parse_status == "ready":
                self._repo.mark_reindex_pending(doc_id)
            attempt = self._repo.claim_document(
                doc_id,
                lease_owner=self._lease_owner,
                lease_seconds=self._lease_seconds,
            )
            if attempt is None:
                return

        kb = self._repo.get_kb(document.kb_id)
        if kb is None:
            return
        source = self._source_path(document)
        if source is None:
            self._fail(doc_id, attempt, SOURCE_MISSING, SOURCE_MISSING_MESSAGE)
            return

        custom = self._repo.list_custom_chunks(doc_id)
        if custom:
            # 导入前编辑过的分块：原样重嵌入（重索引也复用），不再重新切分。
            drafts = _drafts_from_custom(custom)
        else:
            try:
                drafts = self._extract_and_chunk(source, kb)
            except KnowledgeUnsupportedType as exc:
                self._fail(doc_id, attempt, UNSUPPORTED_TYPE, str(exc))
                return
            except KnowledgeExtractionError as exc:
                self._fail(doc_id, attempt, EXTRACT_FAILED, str(exc))
                return
            except KnowledgeChunkError as exc:
                self._fail(doc_id, attempt, exc.code, str(exc))
                return

        records = self._records(document, drafts)
        target = self._vector_target(kb)
        old_rows, recompute, removed_ids = self._plan_diff(document, records)
        vectors, vector_status = self._embed(
            document, kb, records, target, recompute=recompute
        )
        if not self._commit(doc_id, attempt, records, vector_status):
            return
        if vectors and target is not None:
            vector_status = self._write_vectors(
                doc_id, records, vectors, target[1], removed_ids=removed_ids
            )
            self._set_vector_status(doc_id, attempt, vector_status)
        elif vector_status == "failed" and target is not None:
            # 新块已替换旧块但向量没算成：旧向量与新内容不再对应，best-effort 清掉。
            self._discard_vectors(target[1], doc_id)
        # 旧块里有、新块里没有的内容：整篇重算时这里为空，增量时只删这几条 id。
        if removed_ids and target is not None and vector_status != "failed":
            self._delete_vectors(target[1], removed_ids)
        changed_ids = self._changed_chunk_ids(old_rows, records)
        if self._question_generator is not None:
            self._generate_questions(
                document, target, records, changed_ids=changed_ids
            )
        if self._graph_hook is not None:
            try:
                self._graph_hook(document.id)
            except Exception as exc:  # noqa: BLE001 - 图抽取是增强项
                logger.warning(
                    "knowledge graph enqueue skipped: doc={} error={!r}",
                    document.id,
                    exc,
                )
        logger.debug(
            "knowledge ingest finished: doc={} attempt={} chunks={} vector={}"
            " reused={} recompute={} removed={}",
            doc_id,
            attempt,
            len(records),
            vector_status,
            len(records) - len(recompute),
            len(recompute),
            len(removed_ids),
        )

    # ---------- 读取与分块 ----------
    @staticmethod
    def _source_path(document: Document) -> Path | None:
        if not document.source_path:
            return None
        path = Path(document.source_path)
        return path if path.is_file() else None

    @staticmethod
    def _extract_and_chunk(source: Path, kb: KnowledgeBase) -> list[ChunkDraft]:
        return extract_and_chunk(
            source, chunk_size=kb.chunk_size, chunk_overlap=kb.chunk_overlap
        )

    def _records(
        self, document: Document, drafts: list[ChunkDraft]
    ) -> list[ChunkRecord]:
        return [
            ChunkRecord(
                id=chunk_id,
                doc_id=document.id,
                kb_id=document.kb_id,
                workspace_id=document.workspace_id,
                chunk_index=index,
                content=draft.content,
                heading_path=draft.heading_path,
                page=draft.page,
                locator=draft.locator,
                start_offset=draft.start_offset,
                end_offset=draft.end_offset,
                char_count=draft.char_count,
                content_hash=content_digest(draft.content),
                # 块级差分拿 vector_hash 当「向量是否还有效」的键：向量文本包含
                # 文档标题与标题路径，只改标题时裸内容没变但向量已过期。
                vector_hash=content_digest(
                    self._embedding_text_for(document, draft.heading_path, draft.content)
                ),
                search_text=tokenize_index(draft.content, mode=self._tokenizer_mode),
            )
            for index, (chunk_id, draft) in enumerate(
                zip(chunk_ids_for(document.id, drafts), drafts, strict=True)
            )
        ]

    def _vector_key(self, document: Document, record: ChunkRecord) -> str:
        """复现 `_records` 里写进 content_hash 的那个向量文本摘要。"""
        return content_digest(
            self._embedding_text_for(document, record.heading_path, record.content)
        )

    def _plan_diff(
        self, document: Document, records: list[ChunkRecord]
    ) -> tuple[list[StoredChunk], list[int], list[str]]:
        """块级差分：算出「可复用 / 需重算 / 需删除」三类。

        比对键用**向量文本**的哈希而不是 content_hash：`_embedding_text` 会拼上
        文档标题与标题路径，所以标题一改，即使块内容没动向量也已过期。用内容哈希
        做键会把这种情况误判成「可复用」，把过期向量留在库里。

        返回 `(旧块行, 需重算的下标, 需删除的旧 chunk id)`。SQLite 仍然整篇替换，
        差集只用于省下 embedding 与缩小向量窗口。
        """
        old_rows = self._repo.list_chunks(document.id, limit=_MAX_DIFF_CHUNKS)
        if not old_rows:
            return [], list(range(len(records))), []
        reusable = {row.vector_hash for row in old_rows if row.vector_hash}
        recompute = [
            index
            for index, record in enumerate(records)
            if self._vector_key(document, record) not in reusable
        ]
        keep_hashes = {record.content_hash for record in records}
        keep_ids = {record.id for record in records}
        # 全同文文档里多行会共享同一个 content_hash，所以不能只比哈希：还要排除
        # 「这次仍会保留的块 id」，否则活着的块会被登记删除，连带把它的向量抹掉。
        removed = {
            row.id
            for row in old_rows
            if row.content_hash not in keep_hashes and row.id not in keep_ids
        }
        return list(old_rows), recompute, sorted(removed)

    # ---------- embedding（不持 DB 事务） ----------
    def _vector_target(self, kb: KnowledgeBase) -> tuple[Embedder, VectorStore] | None:
        """该库自己的 (embedder, 向量库)；未配置 resolver 时退回复用全局实例。"""
        if self._identity_resolver is not None:
            return self._identity_resolver(kb)
        if self._vector is None:
            return None
        return self._embedder, self._vector

    def _embed(
        self,
        document: Document,
        kb: KnowledgeBase,
        records: list[ChunkRecord],
        target: tuple[Embedder, VectorStore] | None,
        *,
        recompute: list[int] | None = None,
    ) -> tuple[list[list[float]], str]:
        """只对 `recompute` 指定的块算向量；其余块沿用库里已有的向量。

        增量路径下返回的 `vectors` 与 `records[recompute]` 一一对应，由调用方回填。
        """
        if not records or target is None:
            return [], "skipped"
        embedder, vector = target
        if not vector.available:
            return [], "skipped"
        try:
            identity = embedder.identity
        except EmbeddingUnavailable:
            return [], "skipped"
        except EmbeddingError:
            return [], "failed"
        if identity[0] == "none":
            return [], "skipped"
        if self._identity_resolver is None:
            kb_identity = (
                kb.embedding_backend,
                kb.embedding_model,
                kb.embedding_dimensions,
            )
            if kb_identity != identity:
                # 单 embedder 兼容路径：KB 记录的模型与当前 embedder 不一致，
                # 等 reindex/配置修复，不换模型。
                logger.warning(
                    "knowledge embedding mismatch: doc={} kb={}", document.id, kb.id
                )
                return [], "skipped"
        if recompute is not None and len(recompute) < len(records):
            if not recompute:
                # 内容一个字都没变：不调用 embedder，向量零改动。
                return [], "ok"
            pending = [records[index] for index in recompute]
        else:
            pending = records
        texts = [self._embedding_text(document, record) for record in pending]
        try:
            vectors = embedder.embed_documents(texts)
        except EmbeddingUnavailable:
            return [], "skipped"
        except EmbeddingError as exc:
            logger.warning(
                "knowledge {}: doc={} error={}", EMBEDDING_FAILED, document.id, exc
            )
            return [], "failed"
        if len(vectors) != len(texts) or any(
            len(vector) != identity[2] for vector in vectors
        ):
            logger.warning(
                "knowledge {}: doc={} expected_dims={}",
                EMBEDDING_FAILED,
                document.id,
                identity[2],
            )
            return [], "failed"
        return vectors, "pending"

    @staticmethod
    def _embedding_text(document: Document, record: ChunkRecord) -> str:
        return Ingestor._embedding_text_for(
            document, record.heading_path, record.content
        )

    @staticmethod
    def _embedding_text_for(document: Document, heading_path: str, content: str) -> str:
        parts = (document.title, heading_path, content)
        return "\n".join(part for part in parts if part)

    # ---------- 入库期问题生成（doc2query） ----------
    def _generate_questions(
        self,
        document: Document,
        target: tuple[Embedder, VectorStore] | None,
        records: list[ChunkRecord],
        *,
        changed_ids: set[str] | None = None,
    ) -> None:
        """提交后生成问题并作为独立行索引；任何失败只降级，不改变文档状态。

        `changed_ids` 非空时只给这些块生成（块级增量），其余块的问题沿用旧行。
        """
        generator = self._question_generator
        if generator is None:
            return
        if not records:
            self._replace_questions(document.id, [], [], target)
            return
        questions: list[QuestionRecord] = []
        texts: list[str] = []
        for index, record in enumerate(records):
            if changed_ids is not None and record.id not in changed_ids:
                continue
            prev_content = records[index - 1].content if index > 0 else ""
            next_content = (
                records[index + 1].content if index + 1 < len(records) else ""
            )
            try:
                generated = generator.generate(
                    record.content,
                    prev_content=prev_content,
                    next_content=next_content,
                    doc_name=document.title,
                    question_count=self._question_count,
                )
            except QuestionGenerationError as exc:
                logger.warning(
                    "knowledge question generation failed: doc={} chunk={} error={}",
                    document.id,
                    record.id,
                    exc,
                )
                continue
            except Exception as exc:  # noqa: BLE001 - 生成是增强项，逐块失败逐块跳过
                logger.warning(
                    "knowledge question generation error: doc={} chunk={} error={!r}",
                    document.id,
                    record.id,
                    exc,
                )
                continue
            for offset, question in enumerate(generated[: self._question_count]):
                questions.append(
                    QuestionRecord(
                        id=question_id(record.id, offset),
                        chunk_id=record.id,
                        doc_id=document.id,
                        kb_id=document.kb_id,
                        workspace_id=document.workspace_id,
                        chunk_index=record.chunk_index,
                        question_index=offset,
                        question=question,
                        search_text=question_search_text(question, document.title),
                    )
                )
                texts.append(
                    f"{document.title}\n{question}" if document.title else question
                )
        if changed_ids is not None:
            # 增量路径：只替换变了那些块的问题行，其余块的问题原样保留。
            if not questions:
                return
            self._replace_questions(
                document.id, questions, texts, target, only_chunk_ids=changed_ids
            )
            return
        self._replace_questions(document.id, questions, texts, target)

    def _replace_questions(
        self,
        doc_id: str,
        questions: list[QuestionRecord],
        texts: list[str],
        target: tuple[Embedder, VectorStore] | None,
        *,
        only_chunk_ids: set[str] | None = None,
    ) -> None:
        try:
            self._repo.replace_questions(doc_id, questions, only_chunk_ids=only_chunk_ids)
        except Exception as exc:  # noqa: BLE001 - 问题只是召回增强
            logger.warning(
                "knowledge question rows skipped: doc={} error={!r}", doc_id, exc
            )
            return
        if not questions or target is None:
            return
        embedder, vector = target
        if not vector.available:
            return
        try:
            vectors = embedder.embed_documents(texts)
        except (EmbeddingUnavailable, EmbeddingError) as exc:
            logger.warning(
                "knowledge question vectors skipped: doc={} error={}", doc_id, exc
            )
            return
        if len(vectors) != len(questions):
            logger.warning(
                "knowledge question vectors skipped: doc={} expected={} got={}",
                doc_id,
                len(questions),
                len(vectors),
            )
            return
        for start in range(0, len(questions), self._batch_size):
            batch = questions[start : start + self._batch_size]
            batch_vectors = vectors[start : start + self._batch_size]
            try:
                vector.upsert(batch, batch_vectors)
            except VectorStoreError as exc:
                logger.warning(
                    "knowledge question vector batch failed: doc={} offset={} error={}",
                    doc_id,
                    start,
                    exc,
                )
                break

    # ---------- SQLite 提交（单事务） ----------
    def _commit(
        self,
        doc_id: str,
        attempt: int,
        records: list[ChunkRecord],
        vector_status: str,
    ) -> bool:
        try:
            return self._repo.commit_chunks(
                doc_id,
                attempt=attempt,
                chunks=records,
                index_version=index_version_for(self._tokenizer_mode),
                vector_status=vector_status,
            )
        except sqlite3.IntegrityError as exc:
            if _FOREIGN_KEY_FAILURE in str(exc):
                # 文档在加载与提交之间被删除：静默退出，不重建状态、不记 failed。
                logger.info("knowledge document deleted before commit: {}", doc_id)
                return False
            raise

    # ---------- 向量（提交后 best-effort） ----------
    def _write_vectors(
        self,
        doc_id: str,
        records: list[ChunkRecord],
        vectors: list[list[float]],
        vector: VectorStore,
        *,
        removed_ids: list[str] | None = None,
    ) -> str:
        """先写后删：只 upsert 本次重算的块，再把内容已消失的旧块删掉。

        `vectors` 与 `records` 一一对应（整篇路径）或只覆盖部分块（增量路径，
        未覆盖的位置为空列表）。Chroma 没有跨批事务：先删会让整篇进入几十毫秒到
        几秒的「向量真空期」，检索抖动；先写最坏是暂时多出几条旧块，可被
        `repair(vectors=True)` 对账收敛，永远不会少一条。
        """
        pending = [
            (record, values)
            for record, values in zip(records, vectors, strict=False)
            if values
        ]
        if pending and not vector.available:
            # 向量后端没起来：旧向量留着（至少还能命中旧内容），不写不删。
            return "skipped"
        written = 0
        for start in range(0, len(pending), self._batch_size):
            batch = pending[start : start + self._batch_size]
            try:
                vector.upsert(
                    [item[0] for item in batch], [item[1] for item in batch]
                )
            except VectorStoreError as exc:
                logger.warning(
                    "knowledge vector batch failed: doc={} offset={} error={}",
                    doc_id,
                    start,
                    exc,
                )
                break
            written += len(batch)
        ok = written == len(pending)
        if removed_ids:
            self._delete_vectors(vector, removed_ids)
        if ok:
            return "ok"
        return "partial" if written else "failed"

    def _delete_vectors(self, vector: VectorStore, chunk_ids: list[str]) -> None:
        """删掉这些 chunk 的向量；读旧块拓扑之外的兜底清理，失败只记日志。"""
        if not chunk_ids or not vector.available:
            return
        delete_ids = getattr(vector, "delete_ids", None)
        try:
            if delete_ids is not None:
                delete_ids(chunk_ids)
                return
            logger.warning(
                "knowledge vector store lacks delete_ids: skipped {} chunks",
                len(chunk_ids),
            )
        except VectorStoreError as exc:
            logger.warning(
                "knowledge vector delete failed: chunks={} error={}",
                len(chunk_ids),
                exc,
            )

    def _changed_chunk_ids(
        self, old_rows: list[StoredChunk], records: list[ChunkRecord]
    ) -> set[str] | None:
        """需要重新生成问题的块 id。

        - 首次入库（无旧块）返回 `None`：问题行整篇重建；
        - 增量路径返回真实集合（可能为空）：只替换这些块的问题行，其余保持原样。
        """
        if not old_rows:
            return None
        known = {row.content_hash for row in old_rows}
        return {record.id for record in records if record.content_hash not in known}

    def _set_vector_status(self, doc_id: str, attempt: int, status: str) -> None:
        if not self._repo.set_vector_status(doc_id, status, attempt=attempt):
            logger.info(
                "knowledge vector status skipped (stale/deleted): doc={} status={}",
                doc_id,
                status,
            )

    def _discard_vectors(self, vector: VectorStore, doc_id: str) -> None:
        if not vector.available:
            return
        try:
            vector.delete_document(doc_id)
        except VectorStoreError as exc:
            logger.warning("knowledge stale vector cleanup failed: doc={} error={}", doc_id, exc)

    # ---------- 失败路径 ----------
    def _fail(self, doc_id: str, attempt: int, code: str, message: str) -> None:
        self._repo.fail_document(
            doc_id, attempt=attempt, error_code=code, error_message=message
        )
