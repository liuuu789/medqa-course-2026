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
    collection = db.clean_docs
    records = list(collection.find({"active": {"$ne": False},
                                    "review_status": {"$ne": "pending"}}, {"_id": 0}))
    atomic_text(CLEAN_CORPUS, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    from ingest import build_dict
    from kb.sync import build_question_bank
    entity_dict = build_dict(records)
    atomic_text(DICT_PATH, json.dumps(entity_dict, ensure_ascii=False, indent=2))
    build_question_bank()
    return {"documents": len(records), "entities": len(entity_dict)}
