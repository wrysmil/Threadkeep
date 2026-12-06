"""VectorStore 运行期降级：依赖缺失 / 推理异常（D1/D4）。"""
from __future__ import annotations

import pytest

from threadkeep.memory.vector.settings import VectorSettings
from threadkeep.memory.vector.store import VectorStore


def _settings(**kw) -> VectorSettings:
    base = {"enabled": True, "dimensions": 4, "device": "cpu"}
    base.update(kw)
    return VectorSettings(**base)


def test_missing_chromadb_is_survivable(tmp_path, monkeypatch):
    """D1：未装 chromadb → 所有方法返回空/false，不抛。"""
    monkeypatch.setattr(VectorStore, "_do_load", lambda self: (_ for _ in ()).throw(ImportError("no chromadb")))
    s = VectorStore(_settings(), workspace=tmp_path)
    s._initialize_now()
    assert s.state == "failed"
    assert s.search("x") == []
    assert s.count() == 0
    assert s.remove("m1") is False


def test_encode_exception_is_swallowed(tmp_path):
    """D4：encode 抛异常 → 吞掉返回 []，主流程不受影响。"""

    class _Boom:
        def get_sentence_embedding_dimension(self):
            return 4

        def encode(self, texts, normalize_embeddings=True):
            raise RuntimeError("cuda oom")

    s = VectorStore(_settings(), workspace=tmp_path)
    s._activate(_Boom(), object())
    assert s.search("x") == []
    assert s.upsert("m1", "内容", {}) is False


def test_search_prefilters_and_boundedly_supplements_legacy_metadata(tmp_path):
    class _Model:
        def get_sentence_embedding_dimension(self):
            return 4

        def encode(self, texts, normalize_embeddings=True):
            return type("_Array", (), {"tolist": lambda self: [[1, 0, 0, 0]]})()

    class _Collection:
        def __init__(self):
            self.calls = []

        def query(self, **kwargs):
            self.calls.append(kwargs)
            if "where" in kwargs:
                return {
                    "ids": [["current-1", "current-2"]],
                    "distances": [[.12, .14]],
                }
            unfiltered = ["current-1", "current-2", "legacy"]
            return {
                "ids": [unfiltered[: kwargs["n_results"]]],
                "distances": [[.12, .14, .16][: kwargs["n_results"]]],
            }

    collection = _Collection()
    store = VectorStore(_settings(), workspace=tmp_path)
    store._activate(_Model(), collection)
    hits = store.search("query", limit=3, workspace_ids=("a", "b"), memory_type="fact")
    assert hits == [("current-1", .88), ("current-2", .86), ("legacy", .84)]
    assert collection.calls[0]["where"] == {
        "$and": [{"workspace_id": {"$in": ["a", "b"]}}, {"type": "fact"}]
    }
    assert collection.calls[0]["n_results"] == 3
    assert collection.calls[1]["n_results"] == 5


def test_metadata_query_failure_falls_back_to_unfiltered(tmp_path):
    class _Model:
        def get_sentence_embedding_dimension(self):
            return 4

        def encode(self, texts, normalize_embeddings=True):
            return type("_Array", (), {"tolist": lambda self: [[1, 0, 0, 0]]})()

    class _Collection:
        def query(self, **kwargs):
            if "where" in kwargs:
                raise RuntimeError("old index")
            return {"ids": [["legacy"]], "distances": [[.2]]}

    store = VectorStore(_settings(), workspace=tmp_path)
    store._activate(_Model(), _Collection())
    assert store.search("query", limit=2, workspace_ids=("a",)) == [("legacy", .8)]


@pytest.mark.parametrize("fallback_fails", [False, True])
def test_legacy_fallback_preserves_metadata_filtered_candidate(tmp_path, monkeypatch, fallback_fails):
    class _Collection:
        def query(self, **kwargs):
            if "where" in kwargs:
                return {"ids": [["scoped"]], "distances": [[.2]]}
            if fallback_fails:
                raise RuntimeError("legacy query unavailable")
            return {"ids": [["other", "other-2", "other-3"]], "distances": [[.01, .02, .03]]}

    store = VectorStore(_settings(), workspace=tmp_path)
    monkeypatch.setattr(store, "_ready", lambda: True)
    monkeypatch.setattr(store, "_encode", lambda _texts: [[1, 0, 0, 0]])
    store._collection = _Collection()
    hits = dict(store.search("query", limit=2, workspace_ids=("a",)))
    assert hits["scoped"] == .8
    assert len(hits) == (1 if fallback_fails else 2)
