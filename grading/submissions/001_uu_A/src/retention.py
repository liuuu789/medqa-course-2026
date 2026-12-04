"""按内容保存原始来源和清洗版本，保留可查询的当前集合。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing

from config import CORPUS_DIR

ARCHIVE_PATH = CORPUS_DIR / "retention.sqlite3"
MIN_DOCUMENTS = 10_001
COLLECTIONS = ("raw_kb", "clean_kb")


class Retention:
    def __init__(self, db=None):
        self.db = db

    def __enter__(self):
        self.local = sqlite3.connect(ARCHIVE_PATH, timeout=30)
        self.local.execute("""
            CREATE TABLE IF NOT EXISTS versions (
                kind TEXT NOT NULL, version TEXT NOT NULL, doc_id TEXT NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY (kind, version)
            )
        """)
        return self

    def __exit__(self, *exc):
        self.local.close()

    def save(self, kind: str, record: dict) -> str:
        payload = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        version = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        doc_id = record.get("doc_id") or ""
        with self.local:
            self.local.execute(
                "INSERT OR IGNORE INTO versions VALUES (?, ?, ?, ?)",
                (kind, version, doc_id, payload),
            )
        if self.db is not None:
            self.db[f"{kind}_versions"].update_one(
                {"_id": version},
                {"$setOnInsert": {"doc_id": doc_id, "record": record}},
                upsert=True,
            )
        return version

    def preserve_previous(self):
        # 迁移旧 Mongo 快照及历史文件，随后才允许刷新当前结果。
        if self.db is not None:
            for kind, collection in zip(("raw", "clean"), COLLECTIONS):
                for record in self.db[collection].find({}, {"_id": 0}):
                    self.save(kind, record)
        snapshot = CORPUS_DIR / "clean_docs.jsonl"
        if snapshot.exists():
            with snapshot.open(encoding="utf-8") as source:
                for line in source:
                    if line.strip():
                        self.save("clean", json.loads(line))


def restore_versions(db):
    """从本地留存库补回 MongoDB 历史集合。"""
    from pymongo import UpdateOne

    with closing(sqlite3.connect(f"{ARCHIVE_PATH.as_uri()}?mode=ro", uri=True)) as local:
        for kind in ("raw", "clean"):
            rows = local.execute("SELECT version, doc_id, payload FROM versions WHERE kind = ?", (kind,))
            while batch := rows.fetchmany(500):
                db[f"{kind}_versions"].bulk_write([
                    UpdateOne({"_id": version},
                              {"$setOnInsert": {"doc_id": doc_id, "record": json.loads(payload)}},
                              upsert=True)
                    for version, doc_id, payload in batch
                ], ordered=False)


def audit(db=None):
    # 用读写方式打开：WAL 模式下只读连接遇到未 checkpoint 的日志会报 readonly database
    with closing(sqlite3.connect(ARCHIVE_PATH, timeout=30)) as local:
        rows = local.execute("SELECT kind, COUNT(*), COUNT(DISTINCT NULLIF(doc_id, '')) "
                             "FROM versions GROUP BY kind").fetchall()
    result = {"local": {kind: {"versions": versions, "documents": docs}
                        for kind, versions, docs in rows}}
    if db is not None:
        result["mongo"] = {}
        for kind, collection in zip(("raw", "clean"), COLLECTIONS):
            result["mongo"][kind] = {
                "documents": db[collection].count_documents({}),
                "versions": db[f"{kind}_versions"].count_documents({}),
            }
        raw_ids = set(db[COLLECTIONS[0]].distinct("doc_id"))
        clean_ids = set(db[COLLECTIONS[1]].distinct("doc_id"))
        result["mongo"]["paired_documents"] = len((raw_ids & clean_ids) - {"", None})
        result["mongo"]["clean_without_raw"] = len(clean_ids - raw_ids)
        result["mongo"]["source_missing"] = db[COLLECTIONS[0]].count_documents({
            "$or": [{field: {"$in": [None, ""]}} for field in ("source", "url", "date")]
        })
    scopes = [result["local"]] + ([result["mongo"]] if db is not None else [])
    result["passed"] = all(
        scope.get(kind, {}).get("documents", 0) >= MIN_DOCUMENTS
        for scope in scopes for kind in ("raw", "clean")
    )
    if db is not None:
        result["passed"] &= (
            result["mongo"]["paired_documents"] >= MIN_DOCUMENTS
            and result["mongo"]["source_missing"] == 0
            and result["mongo"]["clean_without_raw"] == 0
            and all(result["mongo"][kind]["versions"] >= result["mongo"][kind]["documents"]
                    for kind in ("raw", "clean"))
        )
    return result


if __name__ == "__main__":
    import argparse
    from ingest import get_mongo

    parser = argparse.ArgumentParser(description="核验万条来源与清洗版本留存")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--restore-versions", action="store_true")
    args = parser.parse_args()
    if args.offline and args.restore_versions:
        parser.error("--restore-versions 需要 MongoDB")
    db = None if args.offline else get_mongo()
    if args.restore_versions:
        restore_versions(db)
    result = audit(db)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
