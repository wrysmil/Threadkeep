"""BM25 列权重消融：同一语料、同一题集，只改 content/subject/predicate/tags 的权重。

每个权重组合都跑 keyword（纯词法）和 smart（词法 + 向量 RRF）两种模式，
索引只建一次，权重在查询时生效，所以不需要为每个组合重建向量库。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import tempfile
import time
from pathlib import Path
from statistics import mean, median

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("CHROMA_TELEMETRY", "False")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from loguru import logger

logger.remove()

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PRACTICE = REPO / ".ai-runtime-artifacts/research/2026-12-03-memory-retrieval-benchmark/results.json"
HOLDOUT = REPO / ".ai-runtime-artifacts/research/2026-12-03-memory-hybrid-recall-wu04/final-holdout.json"
K = 5

GRID: dict[str, tuple[float, float, float, float]] = {
    "uniform_1_1_1_1": (1.0, 1.0, 1.0, 1.0),
    "current_1_3_3_2": (1.0, 3.0, 3.0, 2.0),
    "strong_1_5_5_3": (1.0, 5.0, 5.0, 3.0),
    "mild_1_2_2_1": (1.0, 2.0, 2.0, 1.0),
    "subject_only_1_5_1_1": (1.0, 5.0, 1.0, 1.0),
    "predicate_only_1_1_5_1": (1.0, 1.0, 5.0, 1.0),
    "tags_only_1_1_1_5": (1.0, 1.0, 1.0, 5.0),
    "no_structured_1_0_0_0": (1.0, 0.0, 0.0, 0.0),
    "no_tags_1_3_3_0": (1.0, 3.0, 3.0, 0.0),
    "content_heavy_3_1_1_1": (3.0, 1.0, 1.0, 1.0),
}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_suites():
    practice = read_json(PRACTICE)
    facts = {
        mid: {
            "content": fact["content"],
            "subject": fact["subject"],
            "predicate": fact["predicate"],
            "tags": fact["tags"],
            "at": fact["at"],
            "status": fact["status"],
            "superseded_by": fact.get("superseded_by_fact_id"),
        }
        for mid, fact in practice["facts"].items()
    }
    cases = [
        {
            "id": case["id"],
            "query": case["query"],
            "gold": list(case["gold_fact_ids"]),
            "category": case["category"],
            "answerable": bool(case["answerable"]),
            "split": case["split"],
        }
        for case in practice["cases"]
    ]
    holdout = read_json(HOLDOUT)
    holdout_facts = {
        mid: {
            "content": content,
            "subject": subject,
            "predicate": predicate,
            "tags": tags,
            "at": "2026-11-20",
            "status": "current",
            "superseded_by": None,
        }
        for mid, subject, predicate, tags, content in holdout["facts"]
    }
    holdout_cases = [
        {
            "id": cid,
            "query": query,
            "gold": list(gold),
            "category": category,
            "answerable": bool(gold),
            "split": "holdout",
        }
        for cid, query, gold, category in holdout["queries"]
    ]
    return {"practice": (facts, cases), "holdout": (holdout_facts, holdout_cases)}


def build(workspace: Path, facts: dict, model: Path):
    from nanobot.memory.database import MemoryDatabase
    from nanobot.memory.models import Memory
    from nanobot.memory.repository import add_memory
    from nanobot.memory.vector.indexer import MemoryIndexer, set_active_indexer
    from nanobot.memory.vector.settings import VectorSettings
    from nanobot.memory.vector.store import VectorStore

    database = MemoryDatabase(workspace, db_path=workspace / "state.sqlite")
    database.ensure_schema()
    store = VectorStore(
        VectorSettings(enabled=True, local_model_dir=str(model), index_path=str(workspace / "chroma")),
        workspace=workspace,
    )
    deadline = time.monotonic() + 120
    while store.state in {"idle", "loading"} and time.monotonic() < deadline:
        time.sleep(0.05)
    assert store.state == "ready", (store.state, store.error)
    indexer = MemoryIndexer(store, database)
    set_active_indexer(indexer)
    with database.connect() as conn:
        for mid, fact in facts.items():
            at = f"{fact['at']}T00:00:00+00:00"
            memory = Memory(
                id=mid,
                content=fact["content"],
                subject=fact["subject"],
                predicate=fact["predicate"],
                tags=fact["tags"].split(),
                created_at=at,
                updated_at=at,
                last_reviewed_at=at,
            )
            add_memory(conn, memory)
            assert indexer.index(memory), mid
        for mid, fact in facts.items():
            if fact["superseded_by"]:
                conn.execute(
                    "UPDATE memories SET superseded_by = ? WHERE id = ?", (fact["superseded_by"], mid)
                )
    assert store.count() == len(facts)
    return database


def measure(cases, predictions):
    positives = [case for case in cases if case["answerable"]]
    negatives = [case for case in cases if not case["answerable"]]
    ranks = []
    for case in positives:
        gold = set(case["gold"])
        items = predictions[case["id"]]["items"]
        ranks.append((gold, [rank for rank, mid in enumerate(items, 1) if mid in gold]))
    latencies = sorted(predictions[case["id"]]["ms"] for case in cases)
    total_returned = sum(len(predictions[case["id"]]["items"]) for case in cases)
    return {
        "positive": len(positives),
        "negative": len(negatives),
        "top1": sum(1 in match for _, match in ranks),
        "hit5": sum(bool(match) for _, match in ranks),
        "recall5": mean(len(match) / len(gold) for gold, match in ranks) if ranks else 0.0,
        "mrr5": mean(1 / match[0] if match else 0 for _, match in ranks) if ranks else 0.0,
        "precision_returned": (
            sum(len(match) for _, match in ranks) / total_returned if total_returned else None
        ),
        "false_return": sum(bool(predictions[case["id"]]["items"]) for case in negatives),
        "latency_ms": {
            "median": median(latencies),
            "p95": latencies[math.ceil(len(latencies) * 0.95) - 1],
        },
    }


def run_suite(database, cases, weights, mode):
    from nanobot.memory import repository
    from nanobot.memory.semantic_recall import recall_semantic

    original = repository._LEXICAL_BM25_WEIGHTS
    repository._LEXICAL_BM25_WEIGHTS = weights
    try:
        predictions = {}
        for case in cases:
            started = time.perf_counter()
            rows = recall_semantic(
                database,
                case["query"],
                mode=mode,
                limit=K,
                workspace_ids=("default",),
                record_access=False,
            )
            elapsed = (time.perf_counter() - started) * 1000
            predictions[case["id"]] = {
                "items": [memory.id for memory, _ in rows],
                "ms": elapsed,
            }
        return predictions
    finally:
        repository._LEXICAL_BM25_WEIGHTS = original


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    args = parser.parse_args()
    model = args.model.resolve(strict=True)
    suites = load_suites()
    output = {
        "grid": {name: list(weights) for name, weights in GRID.items()},
        "k": K,
        "practice_source": str(PRACTICE.relative_to(REPO)),
        "holdout_source": str(HOLDOUT.relative_to(REPO)),
        "model": str(model),
        "suites": {},
    }
    temp = Path(tempfile.mkdtemp(prefix="zhixu-bm25-ablation-"))
    try:
        for label, (facts, cases) in suites.items():
            database = build(temp / label, facts, model)
            output["suites"][label] = {"record_count": len(facts), "case_count": len(cases), "runs": {}}
            for mode in ("keyword", "smart"):
                for name, weights in GRID.items():
                    predictions = run_suite(database, cases, weights, mode)
                    groups = sorted({case["split"] for case in cases})
                    metrics = {"all": measure(cases, predictions)}
                    for group in groups:
                        selected = [case for case in cases if case["split"] == group]
                        metrics[group] = measure(selected, predictions)
                    output["suites"][label]["runs"][f"{mode}:{name}"] = {
                        "weights": list(weights),
                        "metrics": metrics,
                    }
                    all_metrics = metrics["all"]
                    print(
                        f"{label:8s} {mode:7s} {name:26s} "
                        f"top1={all_metrics['top1']:3d}/{all_metrics['positive']:3d} "
                        f"recall5={all_metrics['recall5']:.3f} mrr5={all_metrics['mrr5']:.3f} "
                        f"false={all_metrics['false_return']:2d}/{all_metrics['negative']:2d} "
                        f"p95={all_metrics['latency_ms']['p95']:.1f}ms",
                        flush=True,
                    )
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"written {args.output}", flush=True)


if __name__ == "__main__":
    main()
