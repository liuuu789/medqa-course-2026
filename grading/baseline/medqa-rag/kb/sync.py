"""方案 B 题库与同步：从清洗语料生成回归问句，并支持 inbox 增量入库。"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid

from clean import clean_document
from config import CHUNKS_FILE, CLEAN_CORPUS, COLLECTION, INBOX_DIR, LOG_DIR, QUESTION_BANK
from ingest import make_chunks
from parser import parse_disease_page
from retention import Retention
from rag.embed import embed_documents
from rag.store import ensure_collection, mongo, qdrant

logger = logging.getLogger("kb_sync")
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


def sync_once(trigger: str = "manual") -> dict:
    stats = json.loads(STATS.read_text(encoding="utf-8")) if STATS.exists() else {
        "runs": 0, "added": 0, "skipped": 0, "failed": 0}
    stats["runs"] += 1
    stats["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
    stats["last_trigger"] = trigger
    added = skipped = failed = 0
    try:
        db = mongo()
        for path in sorted(INBOX_DIR.glob("*.html")):
            try:
                html = path.read_text(encoding="utf-8")
                parsed = parse_disease_page(html)
                name = (parsed.get("name") or "").strip()
                url = f"local://inbox/{path.name}"
                doc_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:32]
                if db.kb_sync_completed.find_one({"_id": doc_id}):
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
                    archive.save("clean", record)
                    db.clean_docs.update_one({"doc_id": doc_id}, {"$set": record}, upsert=True)
                from qdrant_client.http import models as qm
                from rag.embed import probe

                ensure_collection(probe()["dim"])
                client = qdrant()
                chunks = make_chunks(record)
                vectors = embed_documents([c["text"] for c in chunks])
                points = [
                    qm.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, c["chunk_id"])), vector=v, payload=c)
                    for c, v in zip(chunks, vectors)
                ]
                client.upsert(COLLECTION, points=points, wait=True)
                for c in chunks:
                    db.chunk_kb.update_one({"chunk_id": c["chunk_id"]}, {"$set": c}, upsert=True)
                added += len(chunks)
                db.kb_sync_completed.update_one({"_id": doc_id}, {"$setOnInsert": {"completed": True}}, upsert=True)
            except Exception as exc:
                failed += 1
                logger.exception("sync failed %s: %s", path, exc)
    except Exception as exc:
        failed += 1
        logger.exception("sync failed: %s", exc)
    stats.update({"added": stats.get("added", 0) + added, "skipped": stats.get("skipped", 0) + skipped,
                  "failed": stats.get("failed", 0) + failed})
    STATS.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"trigger": trigger, "added_chunks": added, "skipped": skipped, "failed": failed, "stats": stats}


def sync_stats() -> dict:
    data = json.loads(STATS.read_text(encoding="utf-8")) if STATS.exists() else {"runs": 0}
    data["inbox_files"] = len(list(INBOX_DIR.glob("*.html")))
    return data
