"""增量发布已批准的资产；使用临时文件替换，避免API读到半个JSON。"""
from __future__ import annotations
import json
from pathlib import Path
from config import CLEAN_CORPUS, DICT_PATH

def atomic_text(path: Path, text: str):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)

def publish(db):
    collection = db.clean_kb
    records = list(collection.find({"active": {"$ne": False},
                                    "review_status": {"$ne": "pending"}}, {"_id": 0}))
    atomic_text(CLEAN_CORPUS, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    from assets import build_entity_dict, extract_triples
    from config import ASSETS_DIR, TRIPLES_FILE
    from kb.question_bank import build_and_save
    entity_dict = build_entity_dict(records)
    atomic_text(DICT_PATH, json.dumps(entity_dict, ensure_ascii=False, indent=2))
    atomic_text(ASSETS_DIR / "entity_table.json", json.dumps(
        [{"name": name, **meta} for name, meta in entity_dict.items()], ensure_ascii=False))
    temporary = TRIPLES_FILE.with_suffix(".jsonl.tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for record in records:
            for triple in extract_triples(record):
                stream.write(json.dumps(triple, ensure_ascii=False) + "\n")
    temporary.replace(TRIPLES_FILE)
    build_and_save(records)
    return {"documents": len(records), "entities": len(entity_dict)}
