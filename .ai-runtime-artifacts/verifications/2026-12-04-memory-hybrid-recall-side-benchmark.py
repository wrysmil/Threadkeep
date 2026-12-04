"""Isolated SQLite A/B and Chroma candidate-window check. Run from the worktree root."""

import hashlib
import json
import math
import os
import platform
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from types import ModuleType
from unittest.mock import patch

from nanobot.memory import repository
from nanobot.memory.database import MemoryDatabase
from nanobot.memory.models import MemoryType
from nanobot.memory.retrieval import store_adapter, trace
from nanobot.memory.vector.settings import VectorSettings
from nanobot.memory.vector.store import VectorStore

BASE = "4be0b1c8"
SCOPE = {"workspace_ids": ("bench",), "type": MemoryType.FACT}
STAMP = "2026-01-01T00:00:00+00:00"
QUERY = "临时索引测试使用固定合成词来控制低频常见及未命中的查询形态"
FILL = "基准实验中的合成事实记录，用于控制行大小和遍历时的字符串成本。" * 4
CASES = {
    name: [QUERY, *(f"zx{name}{i:02}token" for i in range(1, count))]
    for name, count in [("none", 48), ("rare", 48), ("common", 48), ("short", 3)]
}


def measure(a, b, samples):
    for _ in range(3):
        a()
        b()
    values = [[], []]
    ratios = []
    functions = [a, b]
    for sample in range(samples):
        timings = [0, 0]
        for index in (sample % 2, 1 - sample % 2):
            start = perf_counter_ns()
            functions[index]()
            timings[index] = (perf_counter_ns() - start) / 1_000_000
            values[index].append(timings[index])
        ratios.append(timings[0] / timings[1])
    return {
        "n_per_side": samples,
        "a_ms": metrics(values[0]),
        "b_ms": metrics(values[1]),
        "paired_speedup": round(median(ratios), 3),
    }


def metrics(values):
    ascending = sorted(values)
    return {
        "p50": round(median(values), 4),
        "p95": round(ascending[math.ceil(len(values) * 0.95) - 1], 4),
    }


def populate(database, size):
    database.ensure_schema()

    def make_row(i):
        tokens = ""
        if i % 5 == 0:
            tokens += " " + CASES["common"][1] + " " + CASES["short"][1]
        if i % 113 == 0:
            tokens += " " + CASES["rare"][-1]
        return (
            f"m{i:06}", FILL + tokens, "preference" if i % 11 == 10 else "fact",
            "bench" if i % 4 != 3 else "outside", STAMP, STAMP,
            "2000-01-01T00:00:00+00:00" if i % 17 == 16 else None,
            "m000000" if i % 19 == 18 else None,
        )

    with database.connect() as conn:
        conn.executemany(
            "INSERT INTO memories(id, content, type, workspace_id, created_at, updated_at, "
            "expires_at, superseded_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            map(make_row, range(size)),
        )


class Capture:
    def __init__(self):
        self.statements = []

    def execute(self, sql, params):
        self.statements.append((sql, params))
        return []


def like_sql(terms, capped):
    capture = Capture()
    select = repository._lexical_like_terms if capped else list
    with (
        patch.object(repository, "_lexical_terms", return_value=terms),
        patch.object(repository, "_lexical_like_terms", side_effect=select),
    ):
        repository.search_lexical_recall(capture, QUERY, limit=20, **SCOPE)
    fts, like = capture.statements
    return fts, like


def check_like(database, samples):
    with database.connect() as conn:
        active = conn.execute(
            "SELECT count(*) FROM memories WHERE workspace_id = 'bench' AND type = 'fact' AND "
            + repository.current_memory_sql("memories")
        ).fetchone()[0]
        results = {}
        for name, terms in CASES.items():
            fts_a, a = like_sql(terms, capped=False)
            fts_b, b = like_sql(terms, capped=True)
            assert fts_a == fts_b
            filter_terms = tuple(sql.split("ORDER BY")[0].count(" LIKE ") // 4 for sql, _ in (a, b))
            assert filter_terms == (len(terms), min(8, len(terms)))

            def run(statement):
                return conn.execute(*statement).fetchall()

            ids_a = [row["id"] for row in run(a)]
            ids_b = [row["id"] for row in run(b)]
            assert ids_a == ids_b
            expected = {"none": 0, "rare": None, "common": 60, "short": 60}[name]
            assert (0 < len(ids_a) <= 60) if expected is None else len(ids_a) == expected
            results[name] = {
                "terms": filter_terms,
                "returned": len(ids_a),
                "plans": [[row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
                          for sql, params in (a, b)],
                **measure(lambda: run(a), lambda: run(b), samples),
            }
        return {"visible_current_facts": active, "cases": results}


def legacy_adapter():
    source = subprocess.check_output(
        ["git", "show", f"{BASE}:nanobot/memory/retrieval/store_adapter.py"]
    )
    module = ModuleType("benchmark_legacy_adapter")
    exec(compile(source, f"{BASE}:store_adapter.py", "exec"), module.__dict__)
    return module.MemoryStoreAdapter


class FixedHits:
    def __init__(self, ids):
        self.hits = [(mid, 0.9) for mid in ids]

    def search(self, _query, *, limit):
        return self.hits[:limit]


class CountQueries:
    def __init__(self, database):
        self.database = database
        self.queries = 0

    def trace_sql(self, sql):
        if re.search(r"FROM memories WHERE id =|FROM candidates CROSS JOIN memories", sql, re.I):
            self.queries += 1

    @contextmanager
    def connect(self):
        with self.database.connect() as conn:
            conn.set_trace_callback(self.trace_sql)
            yield conn


def check_vector(database):
    with database.connect() as conn:
        good = [
            row[0] for row in conn.execute(
                "SELECT id FROM memories WHERE workspace_id = 'bench' AND type = 'fact' AND "
                + repository.current_memory_sql("memories") + " ORDER BY id LIMIT 150"
            )
        ]
        dirty = dict(zip((0, 2, 3, 5, 6, 8),
                         ("m000003", "m000016", "m000018", "m000010", "missing-a", "missing-b")))
        mixed = [dirty.get(i, good[i]) for i in range(60)]
        assert len(mixed) == len(set(mixed))
        assert len(repository.get_current_memories(conn, mixed, **SCOPE)) == 54
        isolated = {}
        for name, ids in [("valid_20", good[:20]), ("valid_60", good[:60]),
                          ("valid_150", good), ("mixed_60", mixed)]:
            def individual():
                accepted = []
                for mid in ids:
                    row = repository.get_current_memory(conn, mid, **SCOPE)
                    if row is None:
                        repository.get_current_memory(conn, mid, type=MemoryType.FACT)
                    else:
                        accepted.append(row)
                return accepted

            def batch():
                accepted = repository.get_current_memories(conn, ids, **SCOPE)
                by_id = {row.id: row for row in accepted}
                missing = [mid for mid in ids if mid not in by_id]
                if missing:
                    repository.get_current_memories(conn, missing, type=MemoryType.FACT)
                return [by_id[mid] for mid in ids if mid in by_id]

            rows = individual()
            assert rows == batch()
            counts = []
            for run in (individual, batch):
                counter = CountQueries(database)
                conn.set_trace_callback(counter.trace_sql)
                run()
                conn.set_trace_callback(None)
                counts.append(counter.queries)
            isolated[name] = {"accepted": len(rows), "sql": counts, **measure(individual, batch, 240)}

    entry = {}
    old = legacy_adapter()
    for name, ids, top in [("valid_20_top5", good[:20], 5), ("valid_60_top20", good[:60], 20),
                           ("valid_150_top50", good, 50), ("mixed_60_top20", mixed, 20)]:
        vector = FixedHits(ids)
        params = {"limit": top, "workspace_ids": SCOPE["workspace_ids"], "memory_type": SCOPE["type"]}
        types = (old, store_adapter.MemoryStoreAdapter)
        counters = [CountQueries(database), CountQueries(database)]
        results = [
            adapter(counter, vector_store=vector).search_semantic_scored(QUERY, **params)
            for adapter, counter in zip(types, counters)
        ]
        assert [mem.id for mem, _ in results[0]] == [mem.id for mem, _ in results[1]]
        assert len(results[0]) == top
        one, two = [adapter(database, vector_store=vector) for adapter in types]
        entry[name] = {
            "returned": top, "sql": [counter.queries for counter in counters],
            **measure(lambda: one.search_semantic_scored(QUERY, **params),
                      lambda: two.search_semantic_scored(QUERY, **params), 240),
        }
    return {"equal_full_window": isolated, "old_lazy_vs_new_eager": entry}


def probe_vector_plan(database):
    """Compare the previous IN query with the candidate-first production query."""
    with database.connect() as conn:
        good = [
            row[0] for row in conn.execute(
                "SELECT id FROM memories WHERE workspace_id = 'bench' AND type = 'fact' AND "
                + repository.current_memory_sql("memories") + " ORDER BY id LIMIT 150"
            )
        ]

        class Record:
            def execute(self, sql, params):
                self.statement = sql, params
                return conn.execute(sql, params)

        def plan(statement):
            sql, params = statement
            return [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]

        record = Record()
        repository.get_current_memory(record, good[0], **SCOPE)
        result = {"single_id_plan": plan(record.statement), "cases": {}}
        for count in (20, 60, 150):
            ids = good[:count]
            repository.get_current_memories(record, ids, **SCOPE)
            current = record.statement
            sql, params = current
            select = sql.split(" SELECT ", 1)[1].split(" FROM candidates", 1)[0]
            conditions = sql.split(" WHERE ", 1)[1]
            placeholders = ", ".join("?" for _ in ids)
            previous = (
                f"SELECT {select} FROM memories m WHERE m.id IN ({placeholders}) AND {conditions}",
                params,
            )
            assert sorted(row["id"] for row in conn.execute(*current)) == sorted(
                row["id"] for row in conn.execute(*previous)
            ) == ids
            result["cases"][count] = {
                "plans": [plan(previous), plan(current)],
                **measure(lambda: conn.execute(*previous).fetchall(),
                          lambda: conn.execute(*current).fetchall(), 40),
            }
        return result


class UnitEmbedding:
    def get_embedding_dimension(self):
        return 2

    def encode(self, texts, normalize_embeddings):
        return self

    def tolist(self):
        return [[1.0, 0.0]]


def check_chroma(temp):
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    import chromadb
    from chromadb.config import Settings

    client = chromadb.EphemeralClient(Settings(anonymized_telemetry=False))
    collection = client.create_collection("sidecheck", metadata={"hnsw:space": "cosine"})
    filtered = ["scoped-1", "scoped-2", "scoped-3"]
    legacy = "legacy-local"
    outsiders = [f"other-{i:02}" for i in range(20)]
    ids = outsiders + [legacy] + filtered
    scores = [0.99 - i * 0.006 for i in range(20)] + [0.83, 0.80, 0.79, 0.78]
    collection.add(
        ids=ids, embeddings=[[score, math.sqrt(1 - score**2)] for score in scores],
        metadatas=[{"workspace_id": "outside", "type": "fact"}] * 20
        + [{"type": "fact"}] + [{"workspace_id": "bench", "type": "fact"}] * 3,
    )
    database = MemoryDatabase(temp / "scope-case")
    database.ensure_schema()
    with database.connect() as conn:
        conn.executemany(
            "INSERT INTO memories(id, content, workspace_id, created_at, updated_at) "
            "VALUES (?, 'synthetic record', ?, ?, ?)",
            [(mid, "outside" if mid in outsiders else "bench", STAMP, STAMP) for mid in ids],
        )
    with patch.object(VectorStore, "_start_background_load"):
        store = VectorStore(VectorSettings(enabled=True, dimensions=2), workspace=temp)
    store._activate(UnitEmbedding(), collection)
    scoped_query = collection.query(
        query_embeddings=[[1.0, 0.0]], n_results=20,
        where={"$and": [{"workspace_id": "bench"}, {"type": "fact"}]},
    )
    fallback_query = collection.query(
        query_embeddings=[[1.0, 0.0]], n_results=23, include=["distances", "metadatas"],
    )
    filtered_only = scoped_query["ids"][0]
    unfiltered = fallback_query["ids"][0]
    previous = {}
    for result in (scoped_query, fallback_query):
        for mid, distance in zip(result["ids"][0], result["distances"][0], strict=True):
            score = 1.0 - distance
            previous[mid] = max(previous.get(mid, 0.0), score)
    prior_trim = sorted(previous, key=lambda mid: (-previous[mid], mid))[:20]
    actual = [mid for mid, _ in store.search(
        QUERY, limit=20, workspace_ids=("bench",), memory_type=MemoryType.FACT
    )]
    adapter = store_adapter.MemoryStoreAdapter(database, vector_store=store)
    adapter_args = {"limit": 5, "workspace_ids": ("bench",), "memory_type": MemoryType.FACT}
    with patch.object(repository, "count_semantic_matches_unfiltered", return_value={}):
        final = [mem.id for mem, _ in adapter.search_semantic_scored(QUERY, **adapter_args)]
    assert filtered_only == filtered and prior_trim == outsiders
    assert actual == final == [legacy, *filtered]
    assert legacy in unfiltered
    with database.connect() as conn:
        union = list(dict.fromkeys([*filtered_only, *unfiltered]))
        checked = sorted(row.id for row in repository.get_current_memories(conn, union, **SCOPE))
    assert checked == sorted([legacy, *filtered])
    compatible = [
        mid for mid, metadata in zip(unfiltered, fallback_query["metadatas"][0], strict=True)
        if metadata.get("workspace_id", "bench") == "bench"
        and metadata.get("type", "fact") == "fact"
    ]
    assert compatible == [legacy, *filtered[:2]]

    class FailingSupplement:
        def query(self, **kwargs):
            if "where" not in kwargs:
                raise RuntimeError("synthetic supplement failure")
            return collection.query(**kwargs)

    store._activate(UnitEmbedding(), FailingSupplement())
    failure = [mid for mid, _ in store.search(
        QUERY, limit=20, workspace_ids=("bench",), memory_type=MemoryType.FACT
    )]
    assert failure == filtered
    return {
        "version": chromadb.__version__, "filtered": filtered_only, "unfiltered_23": unfiltered,
        "previous_score_first_trim": prior_trim, "returned_before_sqlite": actual,
        "adapter_results": final, "reject_explicit_metadata_mismatches": compatible,
        "validate_union_before_trim": checked, "supplement_exception_result": failure,
    }


def main():
    if sys.argv[1:] == ["--vector-plan"]:
        with tempfile.TemporaryDirectory(prefix="zhixu-hybrid-plan-") as path:
            db = MemoryDatabase(Path(path))
            populate(db, 20_000)
            print(json.dumps(probe_vector_plan(db), ensure_ascii=True, indent=2))
        return
    sources = [repository.__file__, store_adapter.__file__, sys.modules[VectorStore.__module__].__file__]
    fingerprints = {Path(p).name: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in sources}
    report = {
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "platform": platform.platform(), "legacy_adapter_ref": BASE, "source_sha256": fingerprints,
        "like": {},
    }
    with tempfile.TemporaryDirectory(prefix="zhixu-hybrid-side-") as path:
        temp = Path(path)
        for size in (2_000, 20_000):
            db = MemoryDatabase(temp / str(size))
            populate(db, size)
            report["like"][size] = check_like(db, 24)
            print(f"LIKE {size} rows complete", file=sys.stderr, flush=True)
        with (
            patch.object(trace, "hybrid", lambda **_: None),
            patch.object(trace, "elapsed", lambda **_: None),
            patch.object(repository, "search_semantic_scored", lambda *args, **kwargs: []),
            patch.object(repository, "search_lexical_recall", lambda *args, **kwargs: []),
        ):
            report["vector"] = check_vector(db)
            report["chroma"] = check_chroma(temp)
    end_fingerprints = {Path(p).name: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in sources}
    report["source_changed_during_run"] = end_fingerprints != fingerprints
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
