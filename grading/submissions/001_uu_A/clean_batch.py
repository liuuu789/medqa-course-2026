"""阶段二：raw_kb → clean_kb，并把每次清洗写入 clean_logs（可审计）。

用法：
    python clean_batch.py --limit 5000
"""
from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime

from clean import clean_document, clean_text
from config import LOG_DIR, MONGO_DB, MONGO_URI

logger = logging.getLogger("clean_batch")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "clean_batch.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

TEXT_FIELDS = ("name", "dept", "desc", "plan", "cycle", "interaction", "population", "diet")
LIST_FIELDS = ("symptom", "drug", "check", "prevent", "complication", "followup")


def mongo():
    from pymongo import MongoClient
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    return client[MONGO_DB]


def _length(value) -> int:
    if isinstance(value, list):
        return sum(len(str(item)) for item in value)
    return len(str(value or ""))


def clean_one(raw: dict) -> tuple[dict, dict]:
    raw_text = clean_text(raw.get("html") or raw.get("text") or "")
    record = clean_document(raw)
    record["crawl_time"] = raw.get("crawl_time", "")
    deleted = []
    for field in TEXT_FIELDS + LIST_FIELDS:
        before = raw.get(field)
        after = record.get(field)
        if before and not after:
            deleted.append(field)
    clean_length = sum(_length(record.get(field)) for field in TEXT_FIELDS + LIST_FIELDS)
    status = "success" if record.get("name") else "failed"
    log = {
        "doc_id": raw.get("doc_id", ""), "url": raw.get("url", ""),
        "source": raw.get("source", ""),
        "raw_length": len(raw_text), "clean_length": clean_length,
        "deleted_fields": deleted, "status": status,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
    }
    return record, log


def run(limit: int = 0) -> dict:
    db = mongo()
    db.clean_kb.create_index("doc_id", unique=True)
    db.clean_logs.create_index([("doc_id", 1), ("timestamp", -1)])
    query = {"doc_id": {"$nin": [d["doc_id"] for d in db.clean_logs.find(
        {"status": "success"}, {"doc_id": 1}).limit(50000)]}}
    cursor = db.raw_kb.find(query).batch_size(500)
    if limit:
        cursor = cursor.limit(limit)
    stats = {"scanned": 0, "cleaned": 0, "failed": 0, "logs": 0}
    for raw in cursor:
        stats["scanned"] += 1
        try:
            record, log = clean_one(raw)
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            db.clean_logs.insert_one({
                "doc_id": raw.get("doc_id", ""), "url": raw.get("url", ""),
                "raw_length": len(clean_text(raw.get("html") or "")), "clean_length": 0,
                "deleted_fields": [], "status": "failed", "error": str(exc)[:200],
                "timestamp": datetime.now().isoformat(timespec="seconds")})
            continue
        db.clean_kb.update_one({"doc_id": record["doc_id"]}, {"$set": record}, upsert=True)
        db.clean_logs.insert_one(log)
        stats["cleaned"] += 1
        stats["logs"] += 1
        if stats["scanned"] % 500 == 0:
            print(f"cleaned {stats['scanned']} (failed={stats['failed']})", flush=True)
    logger.info("clean done %s", stats)
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    print(json.dumps(run(args.limit), ensure_ascii=False, indent=2))
