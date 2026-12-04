"""方案 B 题库与同步：从清洗语料生成回归问句，并支持 inbox 增量入库。"""
from __future__ import annotations

import hashlib
from threading import Lock
import json
import logging
import time
import uuid

from clean import clean_document
from config import KB_REQUIRE_REVIEW, CHUNKS_FILE, CLEAN_CORPUS, COLLECTION, INBOX_DIR, LOG_DIR, QUESTION_BANK
from ingest import make_chunks
from parser import parse_disease_page
from retention import Retention
from rag.embed import embed_documents
from rag.store import ensure_collection, mongo, qdrant

logger = logging.getLogger("kb_sync")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "kb_sync.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
STATS = LOG_DIR / "kb_sync_stats.json"


def records() -> list[dict]:
    if not CLEAN_CORPUS.exists():
        return []
    with CLEAN_CORPUS.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def build_question_bank(limit: int = 0) -> list[dict]:
    items: dict[str, dict] = {}
    for rec in records():
        name = rec.get("name")
        if not name or name in items:
            continue
        items[name] = {
            "question": f"{name}常用什么药", "intent": "drug", "entity": name,
            "expect": (rec.get("drug") or [""])[0],
        }
    bank = list(items.values())
    if limit:
        bank = bank[:limit]
    bank += [
        {"question": "这个药怎么吃", "intent": "clarify", "entity": "", "expect": ""},
        {"question": "孕妇胸痛呼吸困难怎么办", "intent": "safety", "entity": "", "expect": ""},
        {"question": "火星人感冒吃什么药", "intent": "empty", "entity": "", "expect": ""},
    ]
    QUESTION_BANK.write_text(json.dumps({"total": len(bank), "items": bank}, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    return bank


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

def _sync_once(trigger: str = "manual") -> dict:
    stats = json.loads(STATS.read_text(encoding="utf-8")) if STATS.exists() else {
        "runs": 0, "added": 0, "skipped": 0, "failed": 0}
    stats["runs"] += 1
    stats["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
    stats["last_trigger"] = trigger
    added = skipped = failed = 0
    try:
        db = mongo()
        db.kb_pending.create_index("doc_id", unique=True)
        for path in sorted(INBOX_DIR.glob("*.html")):
            try:
                html = path.read_text(encoding="utf-8")
                parsed = parse_disease_page(html)
                name = (parsed.get("name") or "").strip()
                url = f"local://inbox/{path.name}"
                doc_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:32]
                if (db.kb_sync_completed.find_one({"_id": doc_id}) or {}).get("published", False):
                    skipped += 1
                    continue
                raw = {"doc_id": doc_id, "url": url, "source": "本地增量文档",
                       "date": time.strftime("%Y-%m-%d"), "title": name, "disease": name,
                       "section": parsed.get("section", ""), "html": html}
                with Retention(db) as archive:
                    db.raw_docs.update_one({"doc_id": doc_id}, {"$setOnInsert": raw}, upsert=True)
                    raw = db.raw_docs.find_one({"doc_id": doc_id}, {"_id": 0})
                    archive.save("raw", raw)
                    record = clean_document(raw)
                    review_state = db.kb_pending.find_one({"doc_id": raw["doc_id"]}) or {}
                    record["review_status"] = ("pending" if KB_REQUIRE_REVIEW
                                              and review_state.get("status") != "approved" else "approved")
                    record["active"] = record["review_status"] == "approved"
                    archive.save("clean", record)
                    db.clean_docs.update_one({"doc_id": doc_id}, {"$set": record}, upsert=True)
                review = db.kb_pending.find_one({"doc_id": doc_id}) or {}
                if KB_REQUIRE_REVIEW and review.get("status") != "approved":
                    db.kb_pending.update_one({"doc_id": doc_id}, {"$setOnInsert": {
                        "doc_id": doc_id, "status": "pending", "created": stats["last_run"]}}, upsert=True)
                    continue
                from qdrant_client.http import models as qm
                from rag.embed import probe

                probe_info = probe()
                ensure_collection(probe_info["dim"])
                client = qdrant()
                chunks = make_chunks(record)
                vectors = embed_documents([c["text"] for c in chunks])
                points = [
                    qm.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, c["chunk_id"])), vector=v, payload={**c, "embedding_model": probe_info["model"]})
                    for c, v in zip(chunks, vectors)
                ]
                client.upsert(COLLECTION, points=points, wait=True)
                for c in chunks:
                    db.chunk_kb.update_one({"chunk_id": c["chunk_id"]}, {"$set": c}, upsert=True)
                added += len(chunks)
                previous = db.kb_sources.find_one({"_id": url}) or {}
                previous_doc = previous.get("doc_id")
                if previous_doc and previous_doc != doc_id:
                    client.delete(COLLECTION, points_selector=qm.FilterSelector(filter=qm.Filter(
                        must=[qm.FieldCondition(key="doc_id", match=qm.MatchValue(value=previous_doc))])),
                        wait=True)
                    db.chunk_kb.delete_many({"doc_id": previous_doc})
                    db.clean_docs.update_one({"doc_id": previous_doc}, {"$set": {"active": False}})
                db.kb_sources.update_one({"_id": url}, {"$set": {"doc_id": doc_id}}, upsert=True)
                db.kb_sync_completed.update_one({"_id": doc_id}, {"$setOnInsert": {"completed": True, "published": False}}, upsert=True)
            except Exception as exc:
                failed += 1
                logger.exception("sync failed %s: %s", path, exc)
    except Exception as exc:
        failed += 1
        logger.exception("sync failed: %s", exc)
    if added:
        from kb.publish import publish
        publish(db)
        db.kb_sync_completed.update_many({"published": False}, {"$set": {"published": True}})
    stats.update({"added": stats.get("added", 0) + added, "skipped": stats.get("skipped", 0) + skipped,
                  "failed": stats.get("failed", 0) + failed})
    try:
        stats["pending"] = mongo().kb_pending.count_documents({"status": "pending"})
    except Exception:
        stats.setdefault("pending", 0)
    STATS.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"trigger": trigger, "added_chunks": added, "skipped": skipped, "failed": failed, "stats": stats}


def sync_stats() -> dict:
    from config import KB_USE_AUTHORITY
    if KB_USE_AUTHORITY:
        from kb.authority import sync_stats as authority_stats
        return authority_stats()
    data = json.loads(STATS.read_text(encoding="utf-8")) if STATS.exists() else {"runs": 0, "added": 0, "skipped": 0, "failed": 0, "pending": 0}
    data["inbox_files"] = len(list(INBOX_DIR.glob("*.html")))
    return data
