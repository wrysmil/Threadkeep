"""诊断：BM25 列权重为什么不影响最终排序。

统计三件事：
1. 有多少查询真的产生了 FTS5 命中（raw 不为空）；
2. 换权重后，返回的 ID 顺序是否变化；
3. 排序键里 BM25 之前的三级（技术标识符、完整短语字段、覆盖数）是否已经决定顺序。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from loguru import logger

logger.remove()

from ablation import GRID, K, load_suites  # noqa: E402

from nanobot.memory import repository  # noqa: E402
from nanobot.memory.database import MemoryDatabase  # noqa: E402
from nanobot.memory.models import Memory  # noqa: E402
from nanobot.memory.repository import add_memory  # noqa: E402
from nanobot.memory.semantic_recall import recall_semantic  # noqa: E402


def build_lexical_only(workspace: Path, facts: dict) -> MemoryDatabase:
    database = MemoryDatabase(workspace, db_path=workspace / "state.sqlite")
    database.ensure_schema()
    with database.connect() as conn:
        for mid, fact in facts.items():
            at = f"{fact['at']}T00:00:00+00:00"
            add_memory(
                conn,
                Memory(
                    id=mid,
                    content=fact["content"],
                    subject=fact["subject"],
                    predicate=fact["predicate"],
                    tags=fact["tags"].split(),
                    created_at=at,
                    updated_at=at,
                    last_reviewed_at=at,
                ),
            )
        for mid, fact in facts.items():
            if fact["superseded_by"]:
                conn.execute(
                    "UPDATE memories SET superseded_by = ? WHERE id = ?", (fact["superseded_by"], mid)
                )
    return database


def fts_hit_count(conn, query: str) -> int:
    terms = [term for term in repository._lexical_terms(query, None) if re.search(r"\w", term)]
    if not terms:
        return 0
    expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
    try:
        row = conn.execute(
            "SELECT count(*) FROM memories_fts WHERE memories_fts MATCH ?", [expression]
        ).fetchone()
    except Exception:
        return 0
    return int(row[0]) if row else 0


def main() -> None:
    suites = load_suites()
    report = {"suites": {}}
    temp = Path(tempfile.mkdtemp(prefix="zhixu-bm25-diagnose-"))
    try:
        for label, (facts, cases) in suites.items():
            database = build_lexical_only(temp / label, facts)
            with database.connect() as conn:
                fts_counts = {case["id"]: fts_hit_count(conn, case["query"]) for case in cases}
            with_fts = [cid for cid, count in fts_counts.items() if count > 0]
            orders: dict[str, dict[str, list[str]]] = {}
            for name, weights in GRID.items():
                original = repository._LEXICAL_BM25_WEIGHTS
                repository._LEXICAL_BM25_WEIGHTS = weights
                try:
                    orders[name] = {
                        case["id"]: [
                            memory.id
                            for memory, _ in recall_semantic(
                                database,
                                case["query"],
                                mode="keyword",
                                limit=K,
                                workspace_ids=("default",),
                                record_access=False,
                            )
                        ]
                        for case in cases
                    }
                finally:
                    repository._LEXICAL_BM25_WEIGHTS = original
            baseline = orders["current_1_3_3_2"]
            changed = {
                name: sorted(
                    cid for cid in baseline if orders[name][cid] != baseline[cid]
                )
                for name in GRID
            }
            changed_with_fts = {
                name: [cid for cid in ids if cid in with_fts] for name, ids in changed.items()
            }
            report["suites"][label] = {
                "case_count": len(cases),
                "queries_with_fts_hits": len(with_fts),
                "queries_with_fts_hits_ids": with_fts,
                "order_changed_vs_current": {name: len(ids) for name, ids in changed.items()},
                "order_changed_and_had_fts": {
                    name: len(ids) for name, ids in changed_with_fts.items()
                },
                "order_changed_examples": {
                    name: ids[:5] for name, ids in changed.items() if ids
                },
            }
            print(label, "cases", len(cases), "with_fts", len(with_fts))
            for name in GRID:
                print(
                    f"  {name:26s} changed={len(changed[name]):3d} "
                    f"changed_with_fts={len(changed_with_fts[name]):3d}"
                )
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    output = Path(__file__).resolve().parent / "diagnose.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("written", output)


if __name__ == "__main__":
    main()
