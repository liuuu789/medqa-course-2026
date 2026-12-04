"""知识库自动化：文件监控 / API 触发 / 定时任务共用同一套增量入库逻辑。"""
from __future__ import annotations

import hashlib
from threading import Lock
import json
import logging
import time
from pathlib import Path

from build_graph import build, driver
from clean import clean_text, clean_document
from config import INBOX_DIR, KB_REQUIRE_REVIEW, LOG_DIR, MONGO_DB, MONGO_URI
from kb.question_bank import build_and_save, load_bank
from parser import parse_disease_page
from retention import Retention

logger = logging.getLogger("kb_sync")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "kb_sync.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

STATS_FILE = LOG_DIR / "kb_sync_stats.json"


def _load_stats() -> dict:
    if STATS_FILE.exists():
        return json.loads(STATS_FILE.read_text(encoding="utf-8"))
    return {"runs": 0, "added": 0, "skipped": 0, "failed": 0, "pending": 0, "last_run": None}


def _save_stats(stats: dict) -> None:
    STATS_FILE.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")


def get_mongo():
    from pymongo import MongoClient
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
    client.admin.command("ping")
    return client[MONGO_DB]


def _doc_from_html(path: Path) -> dict:
    html = path.read_text(encoding="utf-8")
    parsed = parse_disease_page(html)
    name = clean_text(parsed.get("name"))
    url = f"local://inbox/{path.name}"
    doc_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:32]
    return {
        "doc_id": doc_id, "url": url, "source": "本地增量文档", "date": time.strftime("%Y-%m-%d"),
        "title": name, "dept": clean_text(parsed.get("dept")), "disease": name,
        "section": clean_text(parsed.get("section")), "html": html,
    }


def _add_to_graph(record: dict, db) -> int:
    """单条记录增量建图，复用参数化 Cypher，避免整图重建。"""
    from assets import extract_triples
    triples = extract_triples(record)
    grouped: dict[str, list[dict]] = {}
    for t in triples:
        grouped.setdefault(t["relation"], []).append(t)
    drv = driver()
    with drv.session() as s:
        s.run(
            "MERGE (d:Disease {name: $name}) SET d.dept = $dept, d.source = $source, d.url = $url, d.plan = $plan, d.cycle = $cycle, d.desc = $desc",
            name=record["name"], dept=record.get("dept", ""), source=record.get("source", ""), url=record.get("url", ""), plan=record.get("plan", ""), cycle=record.get("cycle", ""), desc=record.get("desc", ""),
        )
        for rel, rows in grouped.items():
            target = "Drug" if rel == "INTERACTS_WITH" else None
            from schema import RELATIONS
            if rel not in RELATIONS:
                continue
            target = RELATIONS[rel]["target"]
            source_label = "Drug" if rel == "INTERACTS_WITH" else "Disease"
            cypher = (
                f"UNWIND $rows AS row MATCH (a:{source_label} {{name: row.source}}) "
                f"MERGE (b:{target} {{name: row.target}}) MERGE (a)-[r:{rel}]->(b) "
                f"SET r.source_url = row.source_url, r.source_doc = row.source_doc, r.desc = coalesce(row.desc, '')"
            )
            s.run(cypher, rows=rows)
    drv.close()
    return len(triples)


_SYNC_LOCK = Lock()

def sync_once(trigger: str = "manual") -> dict:
    start = time.perf_counter()
    with _SYNC_LOCK:
        try:
            from config import KB_USE_AUTHORITY
            if KB_USE_AUTHORITY:
                from kb.authority import sync
                result = sync(trigger)
            else:
                result = _sync_once(trigger)
        except Exception as exc:
            logger.error("sync failed: %s", type(exc).__name__)
            result = {"trigger": trigger, "failed": 1, "error": type(exc).__name__}
    result.setdefault("scanned", len(list(INBOX_DIR.glob("*.html"))))
    result["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 2)
    logger.info("sync trigger=%s scanned=%s added=%s skipped=%s failed=%s elapsed_ms=%s",
                result.get("trigger", trigger), result["scanned"],
                result.get("added", result.get("added_chunks", 0)),
                result.get("skipped", 0), result.get("failed", 0), result["elapsed_ms"])
    return result

def _sync_once(source: str = "manual") -> dict:
    """扫描 data/inbox 的 HTML，增量入库；按 doc_id 幂等。"""
    stats = _load_stats()
    stats["runs"] += 1
    stats["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
    stats["last_trigger"] = source
    added = skipped = failed = pending = 0
    try:
        db = get_mongo()
        db.raw_kb.create_index("doc_id", unique=True)
        db.clean_kb.create_index("doc_id", unique=True)
        for path in sorted(INBOX_DIR.glob("*.html")):
            try:
                raw = _doc_from_html(path)
                if (db.kb_sync_completed.find_one({"_id": raw["doc_id"]}) or {}).get("published", False):
                    skipped += 1
                    continue
                with Retention(db) as archive:
                    db.raw_kb.update_one({"doc_id": raw["doc_id"]}, {"$setOnInsert": raw}, upsert=True)
                    raw = db.raw_kb.find_one({"doc_id": raw["doc_id"]}, {"_id": 0})
                    archive.save("raw", raw)
                    record = clean_document(raw)
                    review_state = db.kb_pending.find_one({"doc_id": raw["doc_id"]}) or {}
                    record["review_status"] = ("pending" if KB_REQUIRE_REVIEW
                                              and review_state.get("status") != "approved" else "approved")
                    record["active"] = record["review_status"] == "approved"
                    archive.save("clean", record)
                    db.clean_kb.update_one({"doc_id": raw["doc_id"]}, {"$set": record}, upsert=True)
                review = db.kb_pending.find_one({"doc_id": raw["doc_id"]}) or {}
                if KB_REQUIRE_REVIEW and review.get("status") != "approved":
                    db.kb_pending.update_one({"doc_id": raw["doc_id"]}, {"$set": {
                        "doc_id": raw["doc_id"], "name": record["name"], "status": "pending",
                        "created": stats["last_run"],
                    }}, upsert=True)
                    pending += 1
                    continue
                else:
                    previous = db.kb_sources.find_one({"_id": raw["url"]}) or {}
                    previous_doc = previous.get("doc_id")
                    _add_to_graph(record, db)
                    if previous_doc and previous_doc != raw["doc_id"]:
                        drv = driver()
                        with drv.session() as session:
                            session.run("MATCH ()-[r]->() WHERE r.source_doc = $doc DELETE r", doc=previous_doc)
                        drv.close()
                        db.clean_kb.update_one({"doc_id": previous_doc}, {"$set": {"active": False}})
                    db.kb_sources.update_one({"_id": raw["url"]}, {"$set": {"doc_id": raw["doc_id"]}}, upsert=True)
                    added += 1
                db.kb_sync_completed.update_one({"_id": raw["doc_id"]}, {"$setOnInsert": {"completed": True, "published": False}}, upsert=True)
            except Exception as exc:
                failed += 1
                logger.exception("sync failed file=%s err=%s", path, exc)
        if added:
            from kb.publish import publish
            publish(db)
            db.kb_sync_completed.update_many({"published": False}, {"$set": {"published": True}})
        pending = db.kb_pending.count_documents({"status": "pending"})
        stats.update({"added": stats["added"] + added, "skipped": stats["skipped"] + skipped,
                      "failed": stats["failed"] + failed, "pending": pending})
        _save_stats(stats)
        result = {"trigger": source, "added": added, "skipped": skipped, "failed": failed,
                  "pending": pending, "question_bank": len(load_bank()), "stats": stats}
        logger.info("sync %s", result)
        return result
    except Exception as exc:
        stats["failed"] += 1
        _save_stats(stats)
        logger.exception("sync failed: %s", exc)
        return {"trigger": source, "error": str(exc), "stats": stats}


def stats() -> dict:
    from config import KB_USE_AUTHORITY
    if KB_USE_AUTHORITY:
        from kb.authority import sync_stats as authority_stats
        return authority_stats()
    data = _load_stats()
    data["question_bank"] = len(load_bank())
    data["inbox_files"] = len(list(INBOX_DIR.glob("*.html")))
    return data


if __name__ == "__main__":
    print(json.dumps(sync_once("cli"), ensure_ascii=False, indent=2))
