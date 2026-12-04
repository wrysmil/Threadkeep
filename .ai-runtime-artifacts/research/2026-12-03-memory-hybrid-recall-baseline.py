"""Run the approved Chinese practice corpus through the real repository recall entry."""

from __future__ import annotations

import json
import tempfile
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from nanobot.memory.database import MemoryDatabase
from nanobot.memory.models import Memory
from nanobot.memory.repository import add_memory, search_lexical_recall, search_memories

SNAPSHOT = Path(
    "D:/studyspace/project/Zhixu/.ai-runtime-artifacts/research/"
    "2026-12-03-memory-retrieval-benchmark/results.json"
)
OUTPUT = Path(__file__).with_suffix(".json")
K = 5


def load_cases() -> tuple[list[dict], dict[str, dict]]:
    snapshot = json.loads(SNAPSHOT.read_text(encoding="utf8"))
    cases = snapshot["cases"]
    facts = {
        fact_id: fact
        for fact_id, fact in snapshot["facts"].items()
        if fact.get("status") == "current"
    }
    return cases, facts


def seed(database: MemoryDatabase, facts: dict[str, dict]) -> None:
    with database.connect() as conn:
        for fact_id, fact in facts.items():
            add_memory(
                conn,
                Memory(
                    id=fact_id,
                    content=fact["content"],
                    created_at=f"{fact['at']}T00:00:00+00:00",
                    updated_at=f"{fact['at']}T00:00:00+00:00",
                    last_reviewed_at=f"{fact['at']}T00:00:00+00:00",
                    subject=fact["subject"],
                    predicate=fact["predicate"],
                    tags=[part for part in fact["tags"].split() if part],
                ),
            )


def predictions(database: MemoryDatabase, cases: list[dict]) -> tuple[dict, list[float]]:
    output = {}
    elapsed = []
    for case in cases:
        started = time.perf_counter()
        with database.connect() as conn:
            hits = search_lexical_recall(
                conn,
                case["query"],
                limit=K,
                workspace_ids=("default",),
                include_inactive=False,
                now=datetime(2026, 12, 3, tzinfo=timezone.utc),
            )
        elapsed.append((time.perf_counter() - started) * 1000)
        output[case["id"]] = [memory.id for memory, _score in hits]
    return output, elapsed


def legacy_predictions(database: MemoryDatabase, cases: list[dict]) -> dict:
    output = {}
    for case in cases:
        with database.connect() as conn:
            try:
                hits = search_memories(
                    conn,
                    case["query"],
                    limit=K,
                    workspace_ids=("default",),
                    include_inactive=False,
                )
            except sqlite3.OperationalError:
                hits = []
        output[case["id"]] = [memory.id for memory in hits]
    return output


def measure(cases: list[dict], result: dict[str, list[str]]) -> dict:
    positives = [(set(c["gold_fact_ids"]), result[c["id"]]) for c in cases if c["answerable"]]
    negatives = [result[c["id"]] for c in cases if not c["answerable"]]
    overlaps = [(len(gold.intersection(pred)), gold, pred) for gold, pred in positives]
    return {
        "positive": len(positives),
        "negative": len(negatives),
        "top1": sum(bool(pred and pred[0] in gold) for gold, pred in positives),
        "recall5": mean(len(gold.intersection(pred)) / len(gold) for gold, pred in positives),
        "mrr5": mean(
            next((1 / rank for rank, mid in enumerate(pred, 1) if mid in gold), 0.0)
            for gold, pred in positives
        ),
        "false_return": sum(bool(pred) for pred in negatives),
        "precision_returned": sum(hits for hits, _gold, _pred in overlaps)
        / max(1, sum(len(result[c["id"]]) for c in cases)),
    }


def main() -> None:
    cases, facts = load_cases()
    with tempfile.TemporaryDirectory(prefix="zhixu-recall-") as workspace:
        database = MemoryDatabase(Path(workspace))
        database.ensure_schema()
        seed(database, facts)
        result, elapsed = predictions(database, cases)
        legacy = legacy_predictions(database, cases)
    summary = {
        label: measure([case for case in cases if case["split"] == label], result)
        for label in ("dev", "test", "keywords", "short")
    }
    summary["keyword-only-short"] = measure(
        [
            case
            for case in cases
            if case["split"] in {"keywords", "short"}
        ],
        result,
    )
    baseline = json.loads(SNAPSHOT.read_text(encoding="utf8"))["metrics"]
    output = {
        "dataset": "zhixu-memory-practice-v1",
        "mode": "keyword",
        "current_records": len(facts),
        "k": K,
        "latency_ms": {
            "mean": mean(elapsed),
            "p95": sorted(elapsed)[int(len(elapsed) * 0.95) - 1],
        },
        "metrics": summary,
        "before_legacy_keyword": {
            label: measure([case for case in cases if case["split"] == label], legacy)
            for label in ("dev", "test", "keywords", "short")
        },
        "previous_adapted_smart": {
            label: baseline[label]["adapted"]
            for label in ("dev", "test", "keywords", "short")
            if label in baseline
        },
        "predictions": result,
        "legacy_predictions": legacy,
    }
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps({"latency_ms": output["latency_ms"], "metrics": summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
