"""FTS5 真 bm25 分数归一化（修正 1）。"""
from __future__ import annotations

import pytest

from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory, MemoryType
from threadkeep.memory.repository import add_memory, search_lexical_recall, search_semantic_scored

_SEED = [
    ("m1", "user loves creating art and writing stories"),
    ("m2", "creating art is a creative practice"),
    ("m3", "art creation and creative writing"),
    ("m4", "unrelated note about database indexing"),
]


def _seed(tmp_path) -> MemoryDatabase:
    db = MemoryDatabase(tmp_path)
    db.ensure_schema()
    with db.connect() as conn:
        for mid, content in _SEED:
            add_memory(
                conn,
                Memory(
                    id=mid, content=content, type=MemoryType.FACT,
                    created_at="2026-09-16T00:00:00+00:00",
                    updated_at="2026-09-16T00:00:00+00:00",
                ),
            )
    return db


def test_scores_are_within_unit_interval(tmp_path):
    db = _seed(tmp_path)
    with db.connect() as conn:
        scored = search_semantic_scored(conn, "creating art", limit=10)
    assert scored
    assert all(0.0 <= s <= 1.0 for _m, s in scored)


def test_scores_are_monotone_non_increasing(tmp_path):
    db = _seed(tmp_path)
    with db.connect() as conn:
        scores = [s for _m, s in search_semantic_scored(conn, "creating art", limit=10)]
    assert scores == sorted(scores, reverse=True)


def test_scores_are_not_flat_rank_ladder(tmp_path):
    """核心回归：修复前首名恒 1.0、次名恒 0.5，形成阶梯。"""
    db = _seed(tmp_path)
    with db.connect() as conn:
        scored = search_semantic_scored(conn, "creating art", limit=10)
    if len(scored) > 1:
        assert scored[0][1] != scored[-1][1]


def test_top_hit_is_highest_scoring(tmp_path):
    db = _seed(tmp_path)
    with db.connect() as conn:
        scored = search_semantic_scored(conn, "creating art", limit=10)
    assert scored[0][1] == max(s for _m, s in scored)


def test_chinese_substring_still_works(tmp_path):
    """中文子串回退路径（无 bm25 可用）必须仍然可用。"""
    db = MemoryDatabase(tmp_path)
    db.ensure_schema()
    with db.connect() as conn:
        add_memory(
            conn,
            Memory(
                id="cn1", content="用户热爱创作，希望AI主动提供创作灵感",
                type=MemoryType.FACT,
                created_at="2026-09-16T00:00:00+00:00",
                updated_at="2026-09-16T00:00:00+00:00",
            ),
        )
        scored = search_semantic_scored(conn, "创作", limit=10)
    assert [m.id for m, _s in scored] == ["cn1"]
    assert 0.0 <= scored[0][1] <= 1.0


def _recall(tmp_path, query, memories, *, limit=20, **kwargs):
    db = MemoryDatabase(tmp_path)
    db.ensure_schema()
    with db.connect() as conn:
        for memory in memories:
            add_memory(conn, memory)
        return search_lexical_recall(conn, query, limit=limit, **kwargs)


def _memory(mid, content, **kwargs):
    return Memory(
        id=mid, content=content,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        **kwargs,
    )


def test_lexical_bm25_prefers_subject_and_predicate_over_equal_length_content(tmp_path):
    hits = _recall(tmp_path, "缓存模块", [
        _memory("content", "缓存模块的发布记录"),
        _memory("subject", "发布模块的操作记录", subject="缓存模块"),
        _memory("predicate", "发布模块的操作记录", predicate="缓存模块"),
    ])
    assert {memory.id for memory, _ in hits} == {"content", "subject", "predicate"}
    assert hits[0][0].id in {"subject", "predicate"}
    assert hits[-1][0].id == "content"


def test_lexical_unions_fts_and_chinese_substring(tmp_path):
    hits = _recall(tmp_path, "缓存", [
        _memory("whole", "缓存"),
        _memory("substring", "**Where** 发布缓存模块"),
    ])
    assert {memory.id for memory, _ in hits} == {"whole", "substring"}
    assert all(0 <= score <= 1 for _, score in hits)


def test_lexical_recency_uses_only_confirmed_times(tmp_path):
    hits = _recall(tmp_path, "cache", [
        _memory("new", "cache", last_reviewed_at="2026-12-03T00:00:00+00:00"),
        _memory("old", "cache", last_reviewed_at="2026-11-03T00:00:00+00:00"),
        _memory("visited", "cache", last_reviewed_at="2026-06-03T00:00:00+00:00",
                access_count=1000, last_accessed_at="2026-12-03T00:00:00+00:00"),
    ], now="2026-12-03T00:00:00+00:00")
    assert [memory.id for memory, _ in hits] == ["new", "old", "visited"]


def test_recent_body_hit_cannot_overtake_structured_hit(tmp_path):
    hits = _recall(tmp_path, "缓存", [
        _memory("recent-body", "缓存", last_reviewed_at="2026-12-03T00:00:00+00:00"),
        _memory("old-subject", "发布记录", subject="缓存",
                last_reviewed_at="2026-06-03T00:00:00+00:00"),
    ], now="2026-12-03T00:00:00+00:00")
    assert [memory.id for memory, _ in hits] == ["old-subject", "recent-body"]


def test_lexical_exact_identifier_and_escaped_like(tmp_path):
    memories = [
        _memory("go", "Go service"),
        _memory("mango", "mango service"),
        _memory("ci", "CI pipeline"),
        _memory("path", "**Where** src/auth/middleware.ts"),
        _memory("percent", "literal %_ marker"),
        _memory("wildcard", "literal aa marker"),
    ]
    assert [m.id for m, _ in _recall(tmp_path / "go", "Go", memories)] == ["go"]
    assert [m.id for m, _ in _recall(tmp_path / "ci", "CI", memories)] == ["ci"]
    assert [m.id for m, _ in _recall(tmp_path / "path", "src/auth/middleware.ts", memories)] == ["path"]
    assert [m.id for m, _ in _recall(tmp_path / "escaped", "%_", memories)] == ["percent"]


def test_lexical_technical_identifiers_keep_symbols_and_strong_match(tmp_path):
    memories = [
        _memory("path", "**Where** src/auth/middleware.ts"),
        _memory("csharp", "C# service"),
        _memory("cplusplus", "C++ service"),
        _memory("dotnet", ".NET service"),
    ]
    path_query = "What did we learn about src/auth/middleware.ts?"
    assert [m.id for m, _ in _recall(tmp_path / "path", path_query, memories)] == ["path"]
    assert [m.id for m, _ in _recall(tmp_path / "sharp", "C#", memories)] == ["csharp"]
    assert [m.id for m, _ in _recall(tmp_path / "plus", "C++", memories)] == ["cplusplus"]
    assert [m.id for m, _ in _recall(tmp_path / "dotnet", ".NET", memories)] == ["dotnet"]


@pytest.mark.parametrize("query", [
    "src/auth/middleware.ts",
    "定位 src/auth/middleware.ts 的缓存配置",
])
def test_lexical_path_accepts_sentence_punctuation_but_not_path_suffixes(tmp_path, query):
    memories = [
        _memory("extension", "定位 src/auth/middleware.ts.bak 的缓存配置"),
        _memory("hyphen", "定位 src/auth/middleware.ts-old 的缓存配置"),
        _memory("child", "定位 src/auth/middleware.ts/subdir 的缓存配置"),
        _memory("target", "**Where** src/auth/middleware.ts."),
    ]
    assert [m.id for m, _ in _recall(tmp_path, query, memories)] == ["target"]


@pytest.mark.parametrize(("query", "identifier", "near_match"), [
    ("C#", "C#", "C#+"),
    ("C++", "C++", "C+++"),
    (".NET", ".NET", "ASP.NET"),
    ("how do we configure C# in the service deployment notes", "C#", "C#+"),
    ("src/auth/middleware.ts", "src/auth/middleware.ts", "src/auth/middleware.ts.bak"),
    ("定位 src/auth/middleware.ts 的缓存配置", "src/auth/middleware.ts", "src/auth/middleware.ts.bak"),
])
def test_lexical_exact_technical_match_survives_a_full_window(tmp_path, query, identifier, near_match):
    memories = [_memory(f"near-{index}", near_match) for index in range(25)]
    memories.append(_memory("target", "Long technical note. " * 25 + identifier))
    assert [m.id for m, _ in _recall(tmp_path, query, memories, limit=1)] == ["target"]


def test_lexical_windows_path_preserves_drive_in_mixed_query(tmp_path):
    memories = [
        _memory("other-drive", r"D:\src\auth\middleware.ts"),
        _memory("backup", r"C:\src\auth\middleware.ts.bak"),
        _memory("target", r"**Where** C:\src\auth\middleware.ts"),
    ]
    query = r"定位 C:\src\auth\middleware.ts 的缓存配置"
    assert [m.id for m, _ in _recall(tmp_path, query, memories)] == ["target"]


@pytest.mark.parametrize("query", ["C#", "C++", ".NET"])
def test_lexical_language_names_match_in_slash_separated_list(tmp_path, query):
    memories = [_memory("target", "Supported languages and runtimes: C#/C++/.NET")]
    assert [m.id for m, _ in _recall(tmp_path, query, memories)] == ["target"]


def test_lexical_like_supplement_has_fixed_window(tmp_path):
    query = "为什么" + "用户认证" * 12 + "缓存检索架构会失败"
    hits = _recall(
        tmp_path,
        query,
        [_memory("target", "缓存检索架构会失败", subject="用户认证")],
    )
    assert [memory.id for memory, _ in hits] == ["target"]


def test_lexical_filters_scope_type_and_inactive_before_limit(tmp_path):
    memories = [
        _memory("other", "缓存", workspace_id="elsewhere"),
        _memory("expired", "缓存", workspace_id="ws", expires_at="2020-01-01T00:00:00+00:00"),
        _memory("visible", "缓存", workspace_id="ws"),
        _memory("superseded", "缓存", workspace_id="ws", superseded_by="visible"),
        _memory("wrong-type", "缓存", workspace_id="ws", type=MemoryType.SKILL),
    ]
    db = MemoryDatabase(tmp_path)
    db.ensure_schema()
    with db.connect() as conn:
        for memory in memories:
            add_memory(conn, memory)
        hits = search_lexical_recall(
            conn, "缓存", limit=1, workspace_ids=("ws",), type=MemoryType.FACT,
        )
        none = search_lexical_recall(conn, "缓存", limit=1, workspace_ids=())
    assert [memory.id for memory, _ in hits] == ["visible"]
    assert none == []


def test_lexical_keyword_groups_reject_single_shared_entity(tmp_path):
    memories = [
        _memory("project-db", "青禾库存数据库使用 PostgreSQL", subject="青禾库存"),
        _memory("project-release", "青禾库存发版由周岳审批", subject="青禾库存"),
        _memory(
            "person-rent", "陈宁房租每月 4200 元",
            subject="陈宁", predicate="房租",
        ),
    ]
    assert _recall(
        tmp_path / "missing-domain", "青禾库存 生产环境 域名", memories
    ) == []
    assert [m.id for m, _ in _recall(
        tmp_path / "person", "陈宁 房租", memories
    )] == ["person-rent"]


def test_multiword_keywords_work_in_old_body_only_memories(tmp_path):
    memories = [_memory("old", "旧文档记录了认证、缓存和索引")]
    assert [m.id for m, _ in _recall(tmp_path / "en", "query optimizer", [
        _memory("old-en", "The query optimizer uses the smallest index."),
    ])] == ["old-en"]
    assert [m.id for m, _ in _recall(tmp_path / "cn", "认证 缓存 索引", memories)] == ["old"]


@pytest.mark.parametrize("query", ["白露缓存 发布配置", "发布配置 白露缓存"])
def test_lexical_two_chinese_keywords_match_both_groups_in_either_order(tmp_path, query):
    memories = [
        _memory("cache-only", "白露缓存的清理流程"),
        _memory("release-only", "发布配置位于设置页面"),
        _memory("body-only", "先打开白露缓存的设置页面，再修改发布配置。"),
        _memory("split-fields", "请先检查发布配置。", subject="白露缓存"),
    ]
    assert {m.id for m, _ in _recall(tmp_path, query, memories)} == {"body-only", "split-fields"}
