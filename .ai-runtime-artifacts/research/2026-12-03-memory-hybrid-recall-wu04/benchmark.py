"""WU-04：对两个代码快照的真实 smart 入口做离线配对评测。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter
from datetime import datetime, timezone
from functools import partial
from importlib.metadata import version
from pathlib import Path
from statistics import mean, median
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
BASELINE = "4be0b1c8"
GROUPS = ("dev", "test", "keywords", "short", "holdout")
DEV_THRESHOLDS = (0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
K = 5


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value, *, exclusive=False):
    with path.open("x" if exclusive else "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_suites(snapshot, holdout_path):
    practice = read_json(snapshot)
    holdout = read_json(holdout_path)
    independent_facts = {
        mid: dict(content=content, subject=subject, predicate=predicate, tags=tags,
                  at="2026-11-20", status="current")
        for mid, subject, predicate, tags, content in holdout["facts"]
    }
    independent_cases = [
        dict(id=cid, query=query, gold_fact_ids=gold, category=category,
             answerable=bool(gold), split="holdout")
        for cid, query, gold, category in holdout["queries"]
    ]
    return ((practice["facts"], practice["cases"]), (independent_facts, independent_cases))


def measure(cases, predictions, historical):
    positives = [case for case in cases if case["answerable"]]
    negatives = [case for case in cases if not case["answerable"]]
    rows = [predictions[case["id"]] for case in cases]

    def ranks(case):
        gold = set(case["gold_fact_ids"])
        items = predictions[case["id"]]["items"]
        return gold, [rank for rank, (mid, _) in enumerate(items, 1) if mid in gold]

    hits = [ranks(case) for case in positives]
    latencies = sorted(row["ms"] for row in rows)
    total_returned = sum(len(row["items"]) for row in rows)
    negative_totals = Counter(case["category"] for case in negatives)
    negative_returns = Counter(
        case["category"] for case in negatives if predictions[case["id"]]["items"]
    )
    return {
        "positive": len(positives),
        "negative": len(negatives),
        "top1": sum(1 in match for _, match in hits),
        "hit5": sum(bool(match) for _, match in hits),
        "recall5": mean(len(match) / len(gold) for gold, match in hits),
        "mrr5": mean(1 / match[0] if match else 0 for _, match in hits),
        "current_gold_recall5": mean(
            len(match) / len(gold - historical) for gold, match in hits if gold - historical
        ),
        "precision_returned": sum(len(match) for _, match in hits) / total_returned
        if total_returned else None,
        "false_return": sum(bool(predictions[case["id"]]["items"]) for case in negatives),
        "false_return_by_category": {
            category: {"total": negative_totals[category], "false_return": negative_returns[category]}
            for category in sorted(negative_totals)
        },
        "score_floor_counts": dict(Counter(
            "ungated" if row["score_floor"] is None else str(row["score_floor"]) for row in rows
        )),
        "historic_leaks": sum(mid in historical for row in rows for mid, _ in row["items"]),
        "latency_ms": {"median": median(latencies), "p95": latencies[math.ceil(len(rows) * .95) - 1]},
    }


def run_suite(facts, cases, workspace, model, arm):
    import torch

    from nanobot.agent.tools.memory_search import MemoryRecallTool
    from nanobot.memory.database import MemoryDatabase
    from nanobot.memory.models import Memory, MemoryType
    from nanobot.memory.repository import add_memory
    from nanobot.memory.retrieval import store_adapter, trace
    from nanobot.memory.vector.indexer import MemoryIndexer, set_active_indexer
    from nanobot.memory.vector.settings import VectorSettings
    from nanobot.memory.vector.store import VectorStore
    from nanobot.webui.memory_api import semantic_recall_payload
    from nanobot.webui.memory_routes import MemorySettingsHandler, MemorySettingsOperations
    from nanobot.webui.memory_services import MemoryServices
    from nanobot.webui.settings_contracts import SettingsRequest

    database = MemoryDatabase(workspace, db_path=workspace / "state.sqlite")
    database.ensure_schema()
    store = VectorStore(
        VectorSettings(enabled=True, local_model_dir=str(model), index_path=str(workspace / "chroma")),
        workspace=workspace,
    )
    deadline = time.monotonic() + 90
    while store.state in {"idle", "loading"} and time.monotonic() < deadline:
        time.sleep(0.05)
    assert store.state == "ready", (store.state, store.error)
    indexer = MemoryIndexer(store, database)
    set_active_indexer(indexer)
    with database.connect() as conn:
        for mid, fact in facts.items():
            at = f"{fact['at']}T00:00:00+00:00"
            memory = Memory(
                id=mid, content=fact["content"], subject=fact["subject"],
                predicate=fact["predicate"], tags=fact["tags"].split(), created_at=at,
                updated_at=at, last_reviewed_at=at,
            )
            add_memory(conn, memory)
            # Deliberately retain real embeddings for historical rows to exercise read filtering.
            assert indexer.index(memory), mid
        for mid, fact in facts.items():
            successor = fact.get("superseded_by_fact_id")
            if successor:
                conn.execute("UPDATE memories SET superseded_by = ? WHERE id = ?", (successor, mid))
    assert store.count() == len(facts) and set(store.list_ids()) == set(facts)
    assert (workspace / "state.sqlite").is_file() and (workspace / "chroma/chroma.sqlite3").is_file()

    def unavailable(*args, **kwargs):
        raise AssertionError("unexpected memory route")

    services = MemoryServices("default", database)
    route = MemorySettingsHandler(MemorySettingsOperations(
        *[unavailable] * 11, semantic_recall=partial(semantic_recall_payload, services)
    ))
    agent = MemoryRecallTool(lambda: database)
    original_search = store.search
    settings = {}
    if arm == "current":
        assert store_adapter._MIN_VECTOR_SCORE == 0.60
        settings = {
            "fixed": store_adapter._MIN_VECTOR_SCORE,
            "question": store_adapter._QUESTION_MIN_VECTOR_SCORE,
        }

    def web(query, mode="smart", **options):
        request = {"q": [query], "mode": [mode], "limit": [str(K)], "workspace": ["default"]}
        request.update({key: [value] for key, value in options.items()})
        result = route.handle("semantic-recall", SettingsRequest(query=request))
        assert result.status == 200 and result.payload is not None, result
        return result.payload["items"]

    def observed_web(query, **options):
        raw_calls = []
        fusion_calls = []

        def observe_search(*args, **kwargs):
            rows = original_search(*args, **kwargs)
            raw_calls.append(rows)
            return rows

        def observe_fusion(**kwargs):
            fusion_calls.append(kwargs)

        with patch.object(store, "search", side_effect=observe_search):
            with patch.object(trace, "hybrid", side_effect=observe_fusion):
                started = time.perf_counter()
                rows = web(query, **options)
                elapsed = (time.perf_counter() - started) * 1_000
        assert len(raw_calls) == len(fusion_calls) == 1 and raw_calls[0], (arm, query)
        assert all(math.isfinite(score) for _, score in raw_calls[0]), (arm, query)
        fusion = fusion_calls[0]
        return {
            "items": [(item["id"], item["relevance"]) for item in rows],
            "ms": elapsed,
            "score_floor": store_adapter._vector_score_floor(query.strip()[:200]) if settings else None,
            "raw_vector": raw_calls[0],
            "fusion_vector": fusion["vector_hits"],
            "lexical": [(memory.id, score) for memory, score in fusion["fts5_hits"]],
            "merged": fusion["merged"],
            "discarded_inactive": fusion["discarded_inactive"],
            "discarded_invisible": fusion["discarded_invisible"],
        }

    def access_counts():
        with database.connect() as conn:
            return dict(conn.execute("SELECT id, access_count FROM memories").fetchall())

    def threshold_run(threshold, selected):
        with patch.object(store_adapter, "_QUESTION_MIN_VECTOR_SCORE", threshold):
            assert store_adapter._MIN_VECTOR_SCORE == settings["fixed"]
            assert store_adapter._vector_score_floor("缓存") == settings["fixed"]
            assert store_adapter._vector_score_floor("雁灯戏社 开场") == settings["fixed"]
            return {case["id"]: observed_web(case["query"]) for case in selected}

    # Warm the actual route after initialization. Timings exclude the warm-up and index build.
    web(cases[0]["query"])
    before = access_counts()
    dev = [case for case in cases if case["split"] == "dev"]
    dev_sweep = {}
    if settings and dev:
        thresholds = sorted({*DEV_THRESHOLDS, settings["question"]})
        dev_sweep = {str(threshold): threshold_run(threshold, dev) for threshold in thresholds}
    results = {case["id"]: observed_web(case["query"]) for case in cases}
    assert access_counts() == before, "WebUI recall wrote access telemetry"

    async def check_agent():
        for case in cases:
            payload = json.loads(await agent.execute(query=case["query"], mode="smart", limit=K))
            assert "error" not in payload, payload
            rows = [(item["id"], item["relevance"]) for item in payload["items"]]
            assert rows == results[case["id"]]["items"], (case["id"], rows, results[case["id"]]["items"])

    asyncio.run(check_agent())
    accesses = Counter(mid for row in results.values() for mid, _ in row["items"])
    assert access_counts() == {mid: count + accesses[mid] for mid, count in before.items()}
    historical = {mid for mid, fact in facts.items() if fact["status"] != "current"}
    metrics = {}
    for group in GROUPS:
        selected = [case for case in cases if case["split"] == group]
        if selected:
            metrics[group] = measure(selected, results, historical)
            assert metrics[group]["historic_leaks"] == 0, (arm, group)

    probes = {}
    if historical:
        # Insert identical high-similarity candidates after accuracy runs to avoid changing ranking.
        at = "2026-11-20T00:00:00+00:00"
        query = "金丝雀专用索引验证记录"
        with database.connect() as conn:
            for mid, extras in (
                ("P-live", {}), ("P-other", {"workspace_id": "outside"}),
                ("P-type", {"type": MemoryType.PREFERENCE}),
                ("P-old", {"superseded_by": "P-live"}),
                ("P-expired", {"expires_at": "2026-11-21T00:00:00+00:00"}),
            ):
                item = Memory(id=mid, content=query, created_at=at, updated_at=at, **extras)
                add_memory(conn, item)
                assert indexer.index(item), mid
        probes = observed_web(query, type="fact")
        probes["unscoped_engine_vector"] = original_search(query, limit=K)
        assert {mid for mid, _ in probes["unscoped_engine_vector"]} == {
            "P-live", "P-other", "P-type", "P-old", "P-expired"
        }
        assert [mid for mid, _ in probes["items"] if mid.startswith("P-")] == ["P-live"]

    set_active_indexer(None)
    return {
        "record_count": len(facts),
        "indexed_count": len(facts),
        "raw_vector_queries": len(results),
        "vector_thresholds": settings,
        "keyword_or_short_using_question_floor": [
            case["id"] for case in cases
            if settings and case["split"] in {"keywords", "short"}
            and results[case["id"]]["score_floor"] != settings["fixed"]
        ],
        "torch_device": str(store._model.device),
        "dimensions": store.dimensions,
        "torch_threads": torch.get_num_threads(),
        "entry_agreement": len(cases),
        "scope_type_history_expiry_probe": probes,
        "metrics": metrics,
        "predictions": results,
        "dev_sweep": {
            threshold: {"metrics": measure(dev, rows, historical), "predictions": rows}
            for threshold, rows in dev_sweep.items()
        },
    }


def git(worktree, *args):
    return subprocess.check_output(["git", "-C", str(worktree), *args])


def freeze_current(worktree, destination):
    digest = hashlib.sha256()
    for name in sorted(git(worktree, "ls-files", "-z", "nanobot").decode("utf-8").split("\0")):
        if not name:
            continue
        source = worktree / name
        if source.is_file():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            digest.update(name.encode("utf-8") + b"\0" + bytes.fromhex(sha256(target)))
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, default=HERE / "final-holdout.json")
    parser.add_argument("--output", type=Path, default=HERE / "results-final.json")
    parser.add_argument("--worker", choices=("baseline", "current"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--scratch", type=Path)
    args = parser.parse_args()
    args.snapshot = args.snapshot.resolve(strict=True)
    args.model = args.model.resolve(strict=True)
    args.holdout = args.holdout.resolve(strict=True)
    args.output = args.output.resolve()
    if not args.worker and args.output.exists():
        parser.error(f"output already exists: {args.output}; choose a new --output path")
    assert (args.model / "model.safetensors").is_file()
    assert (args.model / "modules.json").is_file()
    suites = load_suites(args.snapshot, args.holdout)
    if args.worker:
        sys.path.insert(0, str(args.source))
        import torch

        import nanobot

        assert Path(nanobot.__file__).is_relative_to(args.source), nanobot.__file__
        torch.set_num_threads(2)
        torch.set_num_interop_threads(1)
        output = {}
        for label, (facts, cases) in zip(("practice", "holdout"), suites, strict=True):
            output[label] = run_suite(facts, cases, args.scratch / label, args.model, args.worker)
            print(args.worker, label, "queries", len(cases), "indexed", len(facts), flush=True)
        write_json(args.scratch / "worker.json", output)
        return

    worktree = HERE.parents[2]
    output = {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "baseline_revision": git(worktree, "rev-parse", BASELINE).decode().strip(),
        "current_head": git(worktree, "rev-parse", "HEAD").decode().strip(),
        "current_tracked_nanobot_diff": git(worktree, "diff", "--name-only", "HEAD", "--", "nanobot")
        .decode().splitlines(),
        "python": sys.version,
        "sqlite": sqlite3.sqlite_version,
        "packages": {name: version(name) for name in ("chromadb", "sentence-transformers", "torch", "transformers")},
        "model": str(args.model),
        "model_weights_sha256": sha256(args.model / "model.safetensors"),
        "practice_source_sha256": sha256(args.snapshot),
        "holdout_filename": args.holdout.name,
        "holdout_sha256": sha256(args.holdout),
        "k": K,
        "cases": [case for _, cases in suites for case in cases],
    }
    worker_env = {
        **os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
        "ANONYMIZED_TELEMETRY": "False", "CHROMA_TELEMETRY": "False",
        "TOKENIZERS_PARALLELISM": "false", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
    }
    with tempfile.TemporaryDirectory(prefix="zhixu-wu04-") as temp:
        temp = Path(temp)
        baseline = temp / "baseline-code"
        archive = temp / "baseline.zip"
        subprocess.run(["git", "-C", str(worktree), "archive", "-o", str(archive), BASELINE, "nanobot"], check=True)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(baseline)
        current = temp / "current-code"
        output["current_nanobot_sha256"] = freeze_current(worktree, current)
        for arm, source in (("baseline", baseline), ("current", current)):
            scratch = temp / arm
            subprocess.run(
                [sys.executable, str(HERE / "benchmark.py"), "--snapshot", str(args.snapshot),
                 "--model", str(args.model), "--holdout", str(args.holdout),
                 "--worker", arm, "--source", str(source), "--scratch", str(scratch)],
                env=worker_env, cwd=temp, check=True,
            )
            output[arm] = read_json(scratch / "worker.json")
    assert sha256(args.snapshot) == output["practice_source_sha256"]
    assert sha256(args.holdout) == output["holdout_sha256"]
    output["finished_utc"] = datetime.now(timezone.utc).isoformat()
    write_json(args.output, output, exclusive=True)
    summary = {
        arm: {key: metrics for suite in output[arm].values() for key, metrics in suite["metrics"].items()}
        for arm in ("baseline", "current")
    }
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
