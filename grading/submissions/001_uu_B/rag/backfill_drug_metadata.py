"""遍历 Qdrant 药品档案点，把 manufacturer/inventor/launch_date 缺失的补齐。

用法：python -m rag.backfill_drug_metadata
"""
from __future__ import annotations

import json

from config import COLLECTION
from rag.drug_metadata import DEFAULTS, fetch_drug_metadata
from rag.store import qdrant

MISSING_VALUES = ("", "未收录", "未知", "暂无", None)


def is_missing(value) -> bool:
    return value in MISSING_VALUES


def drug_name_of(payload: dict) -> str:
    if "药品档案" not in str(payload.get("section") or ""):
        return ""
    for key in ("drug_name", "display_name", "generic_name", "title"):
        value = str(payload.get(key) or "").strip()
        if value and value not in ("未收录", "未知"):
            return value.split("（")[0].split("(")[0].strip()
    return ""


def run(limit: int = 0) -> dict:
    client = qdrant()
    stats = {"scanned": 0, "drug_points": 0, "updated": 0, "unique_drugs": 0}
    updated_drugs = set()
    offset = None
    while True:
        points, offset = client.scroll(
            COLLECTION, limit=256, offset=offset, with_payload=True, with_vectors=False)
        for point in points:
            stats["scanned"] += 1
            payload = point.payload or {}
            name = drug_name_of(payload)
            if not name:
                continue
            stats["drug_points"] += 1
            if all(not is_missing(payload.get(key)) for key in
                   ("manufacturer", "inventor", "launch_date")):
                continue
            meta = fetch_drug_metadata(name)
            client.set_payload(COLLECTION, payload={
                "manufacturer": meta["manufacturer"],
                "inventor": meta["inventor"],
                "launch_date": meta["launch_date"],
                "metadata_source": meta["source"],
            }, points=[point.id])
            stats["updated"] += 1
            updated_drugs.add(name)
            if limit and stats["updated"] >= limit:
                stats["unique_drugs"] = len(updated_drugs)
                return stats
        if offset is None:
            break
    stats["unique_drugs"] = len(updated_drugs)
    return stats


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
