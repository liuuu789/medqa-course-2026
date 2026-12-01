"""离线入库：raw_kb（永久保留）→ clean_kb（可迭代）→ 数据资产。

用法：
    python ingest.py [--limit 0] [--no-mongo]
原始语料来自 data/corpus/raw_docs.jsonl，清洗结果另存 data/corpus/clean_docs.jsonl，两者永久保留。
"""
from __future__ import annotations

import argparse
import os
from tempfile import TemporaryDirectory
import json
import logging
from pathlib import Path

from assets import write_assets, extract_triples
from clean import clean_document
from retention import Retention
from config import CLEAN_CORPUS, CORPUS_DIR, INGEST_LIMIT, LOG_DIR, MONGO_DB, MONGO_URI, RAW_CORPUS

logger = logging.getLogger("ingest")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "ingest.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def get_mongo():
    from pymongo import MongoClient
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
    client.admin.command("ping")
    return client[MONGO_DB]


def iter_raw(limit: int = 0):
    with RAW_CORPUS.open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if limit and i >= limit:
                break
            line = line.strip()
            if line:
                yield json.loads(line)


def load_clean_records(limit: int = 0) -> list[dict]:
    """优先读 Mongo clean_kb，其次读本地 clean_docs.jsonl（保证无数据库也能跑通）。"""
    try:
        db = get_mongo()
        records = list(db.clean_kb.find({"active": {"$ne": False}, "review_status": {"$ne": "pending"}}, {"_id": 0}))
        if records:
            return records[:limit] if limit else records
    except Exception as exc:  # 无数据库时降级为文件
        logger.warning("mongo unavailable, fallback to file: %s", exc)
    if not CLEAN_CORPUS.exists():
        return []
    records = []
    with CLEAN_CORPUS.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                records.append(json.loads(line))
    return records[:limit] if limit else records


def ingest(limit: int = 0, use_mongo: bool = True) -> dict:
    db = None
    if use_mongo:
        db = get_mongo()
        db.raw_kb.create_index("doc_id", unique=True)
        db.clean_kb.create_index("doc_id", unique=True)

    stats = {"scanned": 0, "raw_inserted": 0, "raw_existing": 0, "clean_upserted": 0, "skipped": 0}
    clean_records: list[dict] = []
    triples: list[dict] = []

    with Retention(db) as archive, TemporaryDirectory(dir=CORPUS_DIR) as temp_dir:
        clean_fp_path = Path(temp_dir) / CLEAN_CORPUS.name
        archive.preserve_previous()
        with clean_fp_path.open("w", encoding="utf-8") as clean_fp:
            for raw in iter_raw(limit):
                archive.save("raw", raw)
                stats["scanned"] += 1
                doc_id = raw.get("doc_id") or ""
                if not doc_id:
                    stats["skipped"] += 1
                    continue
                if db is not None:
                    # 原始集合只插入不覆盖：$setOnInsert 保证来源永久保留
                    res = db.raw_kb.update_one({"doc_id": doc_id}, {"$setOnInsert": raw}, upsert=True)
                    if res.upserted_id is not None:
                        stats["raw_inserted"] += 1
                    else:
                        stats["raw_existing"] += 1
                else:
                    stats["raw_inserted"] += 1
                record = clean_document(raw)
                rec_triples = extract_triples(record)
                record["triple_count"] = len(rec_triples)
                clean_records.append(record)
                triples.extend(rec_triples)
                archive.save("clean", record)
                clean_fp.write(json.dumps(record, ensure_ascii=False) + "\n")
                if db is not None:
                    db.clean_kb.update_one({"doc_id": doc_id}, {"$set": record}, upsert=True)
                    stats["clean_upserted"] += 1
        if not limit:
            os.replace(clean_fp_path, CLEAN_CORPUS)

    asset_stats = {} if limit else write_assets(clean_records, triples)
    # 原始来源清单：保证溯源可查
    (CORPUS_DIR / "ingest_stats.json").write_text(
        json.dumps({**stats, **asset_stats, "clean_records": len(clean_records)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("ingest done %s", stats)
    return {**stats, **asset_stats, "clean_records": len(clean_records)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=INGEST_LIMIT)
    ap.add_argument("--no-mongo", action="store_true")
    args = ap.parse_args()
    print(json.dumps(ingest(args.limit, use_mongo=not args.no_mongo), ensure_ascii=False, indent=2))
