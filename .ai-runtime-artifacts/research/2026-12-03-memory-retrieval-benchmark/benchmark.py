"""Paired retrieval benchmark on the repository's synthetic Chinese practice corpus."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import unicodedata
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import mean

import torch
from sentence_transformers import SentenceTransformer

HERE = Path(__file__).resolve().parent
CORPUS = HERE.parent / "2026-11-01-memory-eval"
MODEL = "BAAI/bge-small-zh-v1.5"
REFERENCE_DATE = date(2026, 12, 3)
K = 5
VECTORS = [0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85]
HAN = re.compile(r"[\u3400-\u9fff]+")
PIECES = re.compile(r"[\u3400-\u9fff]+|[a-z0-9][a-z0-9_+.#-]*")
IGNORE = frozenset(("什么", "多少", "怎么", "哪个", "哪些", "这个", "那个", "用户", "项目", "使用", "用什", "我的", "现在", "当前", "分别", "还是", "一下"))

# Structured fields derived from the stored facts. Every arm uses the same facts.
METADATA = """用户|姓名|林澈
用户|职业|前端工程师 React TypeScript
用户|编辑器|VS Code
用户|依赖安装|bun
用户|回复格式|中文 结论 三点
用户|咖啡偏好|燕麦拿铁 无糖
用户|点面口味|香菜 葱
用户|跑步时间|19:30
陈宁|职业与设计工具|产品设计师 Figma
陈宁|咖啡偏好|卡布奇诺 加糖
青禾库存|系统定位|库存管理
青禾库存|前端技术栈|React TypeScript Vite
青禾库存|数据库|PostgreSQL
青禾库存|发布时间|每周四 20:00
青禾库存|发版审批|周岳
青禾库存|上传上限|20MB
星港笔记|应用定位|个人笔记
星港笔记|后端技术栈|Python FastAPI
星港笔记|数据库|SQLite
星港笔记|发布时间|每周日 10:00
青禾库存|发版流程|备份 迁移 部署 健康检查
青禾库存|白屏原因|CDN 缓存
青禾库存|白屏解决方法|清理缓存 静态资源 版本号
用户|常住城市|杭州
用户|常住城市|苏州
青禾库存|发布时间|每周五 19:00
青禾库存|上传上限|50MB
青禾库存|登录方式|邮箱 密码 微信扫码
何川|生日|三月十二日
陈宁|房租|4200"""

SHORT_CASES = {
    "S01": ("缓存", ["F22", "F23"]), "S02": ("白屏", ["F22", "F23"]),
    "S03": ("房租", ["F30"]), "S04": ("扫码", ["F28"]),
    "S05": ("日志", []), "S06": ("退款", []),
    "S07": ("bun", ["F04"]), "S08": ("VS Code", ["F03"]),
    "S09": ("CI", []), "S10": ("Go", []),
    "S11": ("青禾库存/登录方式", ["F28"]), "S12": ("TypeScript Vite", ["F12"]),
}

# One query rewrite per original test question, shared by all arms. These use
# subject and task words, without inserting the stored answer values.
KEYWORD_QUERIES = dict(zip(range(1, 41), """姓名
编辑器
依赖 安装
咖啡
青禾库存 数据库
星港笔记 数据库
青禾库存 上传 上限
青禾库存 发版 审批
回复 格式
咖啡 甜度
点面 香菜 葱
跑步 时间
库存管理 前端
笔记 后端
陈宁 设计 工具
青禾库存 白屏 解决
青禾库存 星港笔记 数据库
青禾库存 前端 星港笔记 后端
咖啡 偏好
青禾库存 发版
常住城市
青禾库存 发布时间
青禾库存 上传上限
青禾库存 白屏
常住城市
青禾库存 发布时间
青禾库存 上传上限
星港笔记 发布时间
星港笔记 数据库
青禾库存 登录方式
青禾库存 微信扫码
职业
用户 生日
手机号码
税后 工资
青禾库存 生产环境 域名
猫 名字
用户 房租
通勤 方式
星港笔记 上传上限""".splitlines(), strict=True))


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def search_units(text):
    units = []
    for word in PIECES.findall(normalized(text)):
        if HAN.fullmatch(word) and len(word) > 2:
            units.extend(word[i:i + width] for width in (2, 3) for i in range(len(word) - width + 1))
        elif len(word) >= 2:
            units.append(word)
    return list(dict.fromkeys(units))


def quote(term):
    return '"' + term.replace('"', '""') + '"'


def read_inputs():
    corpus = json.loads((CORPUS / "corpus.json").read_text(encoding="utf8"))
    evidence_date = {turn["turn_id"]: session["logical_date"] for session in corpus["sessions"] for turn in session["turns"]}
    facts = {}
    for fact, fields in zip(corpus["facts"], METADATA.splitlines(), strict=True):
        subject, predicate, tags = fields.split("|")
        at = max(evidence_date[key] for key in fact["evidence_turn_ids"])
        fact_id = fact["fact_id"]
        facts[fact_id] = dict(fact, subject=subject, predicate=predicate, tags=tags,
                              title=f"{subject} {predicate}", topic=f"{subject}/{predicate}", at=at,
                              pinned=int(fact_id in {"F05", "F21", "F28"}),
                              revisions=int(fact_id in {"F25", "F26", "F27", "F28"}),
                              duplicates=int(fact_id == "F28"))
    cases = [json.loads(line) for line in (CORPUS / "cases.jsonl").read_text(encoding="utf8").splitlines()]
    cases += [dict(c, id="K" + c["id"][1:], split="keywords", query=KEYWORD_QUERIES[int(c["id"][1:])])
              for c in cases if c["split"] == "test"]
    cases += [dict(id=key, split="short", category="短查询", query=query, gold_fact_ids=gold, answerable=bool(gold))
              for key, (query, gold) in SHORT_CASES.items()]
    assert all(bool(case["gold_fact_ids"]) == case["answerable"] and set(case["gold_fact_ids"]) <= facts.keys() for case in cases)
    return facts, cases


def build_lexical_db(facts):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE observation (id TEXT, title TEXT, content TEXT, tool TEXT, type TEXT, project TEXT,
                                  topic TEXT, at TEXT, pinned INT, revisions INT, duplicates INT);
        CREATE VIRTUAL TABLE engram USING fts5(title, content, tool, type, project, topic,
                                               tokenize='trigram remove_diacritics 1');
        CREATE VIRTUAL TABLE zhixu USING fts5(content, subject, predicate, tags);
    """)
    for f in facts.values():
        traits = [f[key] for key in ("title", "content")] + ["", "fact", "benchmark", f["topic"]]
        raw_fields = [f[key] for key in ("content", "subject", "predicate", "tags")]
        rowid = db.execute("INSERT INTO observation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           [f["fact_id"], *traits, *(f[key] for key in ("at", "pinned", "revisions", "duplicates"))]).lastrowid
        db.execute("INSERT INTO engram VALUES (?, ?, ?, ?, ?, ?)", traits)
        db.execute("INSERT INTO zhixu VALUES (?, ?, ?, ?)", [" ".join(search_units(text)) for text in raw_fields])
        assert rowid == db.execute("SELECT max(rowid) FROM zhixu").fetchone()[0]
    return db


def engram_rank(db, query, boosts=True, match_any=False):
    terms = [term.strip('"') for term in query.split() if term.strip('"')]
    direct = [row[0] for row in db.execute("SELECT id FROM observation WHERE topic=? ORDER BY at DESC, rowid DESC", (query,))] if "/" in query else []
    joiner = " OR " if match_any else " AND "
    if any(len(term) < 3 for term in terms):
        fields = ("title", "content", "tool", "type", "project", "topic")
        groups = ["(" + " OR ".join(f"{field} LIKE ? ESCAPE '\\'" for field in fields) + ")" for _ in terms]
        patterns = ["%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for term in terms]
        rows = db.execute("SELECT id FROM observation WHERE " + joiner.join(groups) + " ORDER BY at DESC, rowid DESC",
                          [p for p in patterns for _ in fields])
    else:
        raw = "bm25(engram, 5.0, 1.0, 0.0, 0.0, 0.0, 3.0)"
        multiplier = """ * (1.0 + 0.10*pinned + 0.06/(1.0 + max(0, julianday(?) - julianday(at))/30.0)
                            + 0.04*(revisions+duplicates)/(revisions+duplicates+4.0))""" if boosts else ""
        rows = db.execute(f"SELECT id FROM engram CROSS JOIN observation AS o ON o.rowid=engram.rowid "
                          f"WHERE engram MATCH ? ORDER BY {raw}{multiplier}, id",
                          [joiner.join(map(quote, terms)), *([REFERENCE_DATE.isoformat()] if boosts else [])])
    return list(dict.fromkeys([*direct, *(row[0] for row in rows)]))[:K]


def adapted_text(db, facts, query):
    raw_query = normalized(query).strip()
    units = [unit for unit in search_units(query) if unit not in IGNORE]
    if not units:
        return []
    rows = list(db.execute("SELECT id, bm25(zhixu, 1.0, 3.0, 3.0, 2.0) FROM zhixu "
                           "JOIN observation AS o ON o.rowid=zhixu.rowid WHERE zhixu MATCH ?",
                           (" OR ".join(map(quote, units)),)))
    lexical = dict(rows)
    # Keep a separate literal route so an FTS hit cannot suppress a substring hit.
    for fact_id, fact in facts.items():
        field_text = [normalized(fact[key]) for key in ("topic", "title", "tags", "content")]
        strongest = next((len(field_text) - i for i, text in enumerate(field_text) if raw_query in text), 0)
        covered = sum(any(unit in text for text in field_text) for unit in units)
        short = len(units) == 1 or bool(HAN.fullmatch(raw_query) and len(raw_query) <= 4)
        if strongest or (fact_id in lexical and not short and covered >= max(2, math.ceil(len(units) * 0.15))):
            lexical[fact_id] = (-strongest, lexical.get(fact_id, 0.0), -covered, fact_id)
        else:
            lexical.pop(fact_id, None)
    return sorted(lexical, key=lexical.__getitem__)


def hybrid(lexical, similarities, threshold):
    scores = {}
    vector = sorted((mid for mid, score in similarities.items() if score >= threshold),
                    key=lambda mid: (-similarities[mid], mid))
    for ranked in (lexical, vector):
        for rank, mid in enumerate(ranked, 1):
            scores[mid] = scores.get(mid, 0.0) + 1 / (60 + rank)
    return sorted(scores, key=lambda mid: (-scores[mid], mid))[:K]


def measure(cases, predictions):
    positives = [(set(c["gold_fact_ids"]), predictions[c["id"]]) for c in cases if c["answerable"]]
    negatives = [predictions[c["id"]] for c in cases if not c["answerable"]]
    overlaps = [(len(gold.intersection(pred)), gold, pred) for gold, pred in positives]
    return {
        "positive": len(positives), "negative": len(negatives),
        "top1": sum(bool(pred and pred[0] in gold) for gold, pred in positives),
        "hit5": sum(bool(n) for n, _, _ in overlaps),
        "all5": sum(n == len(gold) for n, gold, _ in overlaps),
        "recall5": mean((n / len(gold) for n, gold, _ in overlaps)) if positives else None,
        "precision_returned": sum(n for n, _, _ in overlaps) / max(1, sum(len(predictions[c["id"]]) for c in cases)),
        "mrr5": mean(next((1 / i for i, mid in enumerate(pred, 1) if mid in gold), 0) for gold, pred in positives) if positives else None,
        "false_return": sum(bool(pred) for pred in negatives),
    }


def dsh_search(args, facts, cases, embeddings):
    calls = {"documents": 0, "queries": 0}
    query_texts = {case["query"] for case in cases}

    class EmbeddingsHandler(BaseHTTPRequestHandler):
        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.reply({"object": "list", "data": [{"id": MODEL, "object": "model"}]})

        def do_POST(self):
            inputs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
            if isinstance(inputs, str):
                inputs = [inputs]
            data = []
            for index, value in enumerate(inputs):
                calls["queries" if value in query_texts else "documents"] += 1
                data.append({"object": "embedding", "index": index, "embedding": embeddings[value]})
            self.reply({"object": "list", "data": data, "model": MODEL})

        def log_message(self, *_):
            pass

    with tempfile.TemporaryDirectory(dir=HERE, prefix="run-") as temporary, ThreadingHTTPServer(("127.0.0.1", 0), EmbeddingsHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env = dict(os.environ, MNEMON_EMBED_ENDPOINT=f"http://127.0.0.1:{server.server_port}/v1",
                   MNEMON_EMBED_PROTOCOL="openai", MNEMON_EMBED_MODEL=MODEL, MNEMON_EMBED_API_KEY="",
                   MNEMON_EMBED_DIMENSIONS="512")
        try:
            ids = list(facts)
            draft = {"schema_version": "1", "source": "chat-export", "insights": [
                {"content": f["content"], "category": "fact", "importance": 3,
                 "entities": [f["subject"]], "tags": [f["predicate"], *f["tags"].split()], "created_at": f["at"] + "T00:00:00Z"}
                for f in facts.values()], "edges": [
                    {"source_index": ids.index(src), "target_index": ids.index(dst), "edge_type": kind, "weight": 1.0}
                    for src, dst, kind in (("F25", "F24", "supersedes"), ("F26", "F14", "supersedes"),
                                           ("F27", "F16", "supersedes"), ("F22", "F23", "causal"))]}
            fixture = Path(temporary) / "draft.json"
            fixture.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf8")
            options = {"env": env, "encoding": "utf8", "capture_output": True, "timeout": 180}
            base = [str(args.mnemon), "--data-dir", temporary, "--store", "default"]
            loaded = subprocess.run([*base, "import", str(fixture), "--no-diff"], **options)
            if loaded.returncode:
                raise RuntimeError(loaded.stdout + loaded.stderr)
            checked = subprocess.run([*base, "--readonly", "embed", "--status"], **options, check=True)
            raw = subprocess.run(["node", str(HERE / "dsh.mjs"), str(args.dsh_modules), str(args.mnemon), temporary],
                                 input=json.dumps({case["id"]: case["query"] for case in cases}, ensure_ascii=False), **options)
            if raw.returncode:
                raise RuntimeError(raw.stdout + raw.stderr)
            dsh = json.loads(raw.stdout)
            by_content = {fact["content"]: mid for mid, fact in facts.items()}
            predictions = {key: [by_content[row["content"]] for row in rows] for key, rows in dsh.items()}
            check = json.loads(checked.stdout)
            assert calls["queries"] >= len(cases) and next((check[key] for key in ("embedded", "embeddings") if key in check), 0) == len(facts), (calls, check)
            return predictions, {"embedding_requests": calls, "embedding_status": check, "scores": dsh}
        finally:
            server.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mnemon", type=Path, required=True, help="Path to the Mnemon 0.2.15 executable")
    parser.add_argument("--dsh-modules", type=Path, required=True, help="DSH profile node_modules directory")
    args = parser.parse_args()
    facts, cases = read_inputs()
    db = build_lexical_db(facts)
    torch.set_num_threads(4)
    model = SentenceTransformer(MODEL, local_files_only=True, device="cpu")
    print(f"Embedding {len(facts)} facts and {len(cases)} queries on CPU", flush=True)
    texts = list(dict.fromkeys([*(fact["content"] for fact in facts.values()), *(case["query"] for case in cases), "availability probe", "embedding probe"]))
    encoded = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    vectors = dict(zip(texts, encoded, strict=True))
    spans = {case["id"]: {mid: float(vectors[case["query"]] @ vectors[f["content"]]) for mid, f in facts.items()} for case in cases}
    lexical = {c["id"]: adapted_text(db, facts, c["query"]) for c in cases}
    dev = [case for case in cases if case["split"] == "dev"]
    calibration = {}
    for cut in VECTORS:
        scores = measure(dev, {c["id"]: hybrid(lexical[c["id"]], spans[c["id"]], cut) for c in dev})
        calibration[cut] = scores

    def dev_quality(threshold):
        scores = calibration[threshold]
        abstention = 1 - scores["false_return"] / scores["negative"]
        return (scores["top1"] / scores["positive"] + scores["recall5"] + abstention,
                scores["precision_returned"], threshold)

    threshold = max(VECTORS, key=dev_quality)
    print(f"Dev threshold selected: {threshold:.2f}. Running installed DSH Memory Spaces", flush=True)
    predictions = {
        "adapted": {c["id"]: hybrid(lexical[c["id"]], spans[c["id"]], threshold) for c in cases},
        "engram": {c["id"]: engram_rank(db, c["query"]) for c in cases},
        "engram_no_boost": {c["id"]: engram_rank(db, c["query"], False) for c in cases},
        "engram_any": {c["id"]: engram_rank(db, c["query"], match_any=True) for c in cases},
    }
    embedding_cache = {text: vector.tolist() for text, vector in vectors.items()}
    predictions["dsh"], dsh_info = dsh_search(args, facts, cases, embedding_cache)
    subsets = {label: [c for c in cases if c["split"] == label] for label in ("dev", "test", "keywords", "short")}
    for name in dict.fromkeys(c["category"] for c in subsets["test"]):
        subsets[f"test/{name}"] = [c for c in subsets["test"] if c["category"] == name]
    summary = {label: {name: measure(subset, ids) for name, ids in predictions.items()}
               for label, subset in subsets.items()}
    sensitivity = {cut: {label: measure(subsets[label], {c["id"]: hybrid(lexical[c["id"]], spans[c["id"]], cut) for c in subsets[label]})
                         for label in ("test", "keywords")} for cut in VECTORS}
    result = {"model": MODEL, "facts": facts, "candidate_pool": "current and historical", "k": K,
              "selected_threshold": threshold, "dev_grid": calibration, "metrics": summary, "dsh": dsh_info,
              "threshold_sensitivity": sensitivity,
              "cases": [dict(c, predictions={name: ids[c["id"]] for name, ids in predictions.items()}) for c in cases]}
    (HERE / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps({key: summary[key] for key in ("test", "keywords", "short")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
