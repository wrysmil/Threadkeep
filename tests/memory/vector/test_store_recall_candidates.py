"""Chroma candidate windows and compatibility with partially indexed metadata."""

import math

import pytest

from threadkeep.memory import repository
from threadkeep.memory.database import MemoryDatabase
from threadkeep.memory.models import Memory, MemoryType
from threadkeep.memory.retrieval import trace
from threadkeep.memory.retrieval.store_adapter import MemoryStoreAdapter
from threadkeep.memory.vector.settings import VectorSettings
from threadkeep.memory.vector.store import VectorStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(VectorStore, "_start_background_load", lambda self: None)
    store = VectorStore(VectorSettings(enabled=True, dimensions=2), workspace=tmp_path)
    monkeypatch.setattr(store, "_ready", lambda: True)
    monkeypatch.setattr(store, "_encode", lambda _texts: [[1.0, 0.0]])
    return store


@pytest.fixture
def chroma_client():
    chromadb = pytest.importorskip("chromadb")
    return chromadb.EphemeralClient(chromadb.Settings(anonymized_telemetry=False))


def test_legacy_candidate_can_fill_slot_after_known_metadata_mismatches(store, chroma_client):
    collection = chroma_client.create_collection(
        "metadata-window", metadata={"hnsw:space": "cosine"}
    )
    other = [f"other-{index:02}" for index in range(20)]
    scores = [0.99 - index * 0.006 for index in range(20)] + [0.83, 0.80, 0.79, 0.78]
    collection.add(
        ids=[*other, "legacy", "scoped-a", "scoped-b", "scoped-c"],
        embeddings=[[score, math.sqrt(1 - score**2)] for score in scores],
        metadatas=(
            [{"workspace_id": "outside", "type": "fact"}] * 10
            + [{"workspace_id": "inside", "type": "preference"}] * 10
            + [{"type": "fact"}]
            + [{"workspace_id": "inside", "type": "fact"}] * 3
        ),
    )
    store._collection = collection

    hits = store.search("query", limit=20, workspace_ids=("inside",), memory_type=MemoryType.FACT)

    assert [mid for mid, _ in hits] == ["legacy", "scoped-a", "scoped-b", "scoped-c"]


def test_overfetch_keeps_live_candidate_after_sqlite_rejects_top_window(
    store, chroma_client, tmp_path, monkeypatch,
):
    collection = chroma_client.create_collection(
        "stale-window", metadata={"hnsw:space": "cosine"}
    )
    stale_ids = [f"stale-{index:02}" for index in range(20)]
    ids = [*stale_ids, "live"]
    scores = [0.99 - index * 0.006 for index in range(20)] + [0.8]
    collection.add(
        ids=ids,
        embeddings=[[score, math.sqrt(1 - score**2)] for score in scores],
        metadatas=[{"workspace_id": "inside", "type": "fact"}] * len(ids),
    )
    store._collection = collection
    db = MemoryDatabase(tmp_path)
    db.ensure_schema()
    args = {"workspace_ids": ("inside",), "memory_type": MemoryType.FACT}
    with db.connect() as conn:
        for mid in ids:
            repository.add_memory(
                conn,
                Memory(
                    id=mid, workspace_id="inside", content="synthetic fact",
                    created_at="2000-01-01T00:00:00+00:00",
                    expires_at=None if mid == "live" else "2001-01-01T00:00:00+00:00",
                ),
            )

    default = store.search("query", limit=20, **args)
    expanded = store.search("query", limit=20, overfetch=20, **args)
    assert [mid for mid, _ in default] == stale_ids
    assert [mid for mid, _ in expanded] == ids

    monkeypatch.setattr(repository, "search_lexical_recall", lambda *args, **kwargs: [])
    monkeypatch.setattr(trace, "hybrid", lambda **kwargs: None)
    monkeypatch.setattr(trace, "elapsed", lambda **kwargs: None)
    hits = MemoryStoreAdapter(db, vector_store=store).search_semantic_scored(
        "query", limit=5, **args,
    )

    assert [memory.id for memory, _ in hits] == ["live"]


@pytest.mark.parametrize(("limit", "overfetch", "expected"), [(3, -4, 3), (3, 500, 6), (60, 500, 110)])
def test_overfetch_bounds_query_and_results(store, limit, overfetch, expected):
    calls = []

    class Collection:
        def query(self, **kwargs):
            calls.append(kwargs["n_results"])
            return {"ids": [[f"m{index}" for index in range(200)]], "distances": [[0.1] * 200]}

    store._collection = Collection()

    assert len(store.search("query", limit=limit, overfetch=overfetch)) == expected
    assert calls == [expected]
