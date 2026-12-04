"""扫描 Qdrant 全部药品卡片，补齐说明书属性（厂商 / 描述 / 说明书来源）。

用法（medqa-rag 目录）：
    python rag/backfill_drug_manual.py --dry-run   # 只统计
    python rag/backfill_drug_manual.py             # 实际写 payload
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from config import AUTHORITY_COLLECTION, COLLECTION  # noqa: E402
from rag.ingest import (DRUG_DESCRIPTION_FALLBACK, DRUG_MANUAL_SOURCE,  # noqa: E402
                        DRUG_MANUFACTURER_FALLBACK)
from rag.store import qdrant  # noqa: E402

MISSING_VALUES = (None, "", "未收录")
FILLS = {
    "manufacturer": DRUG_MANUFACTURER_FALLBACK,
    "description": DRUG_DESCRIPTION_FALLBACK,
    "manual_source": DRUG_MANUAL_SOURCE,
}


def is_drug_point(payload: dict) -> bool:
    return bool(payload.get("drug_name") or str(payload.get("section") or "") == "药品档案")


def scan_collection(client, name: str, apply: bool) -> dict:
    if not client.collection_exists(name):
        return {"exists": False, "scanned": 0, "drug_points": 0,
                "updated_points": 0, "fields_filled": 0}
    offset = None
    scanned = drug_points = 0
    updates: dict[tuple, list] = {}
    while True:
        points, offset = client.scroll(name, limit=1000, offset=offset,
                                       with_payload=True, with_vectors=False)
        for point in points:
            scanned += 1
            payload = point.payload or {}
            if not is_drug_point(payload):
                continue
            drug_points += 1
            fill = {key: value for key, value in FILLS.items()
                    if payload.get(key) in MISSING_VALUES}
            if fill:
                updates.setdefault(tuple(sorted(fill.items())), []).append(point.id)
        if offset is None:
            break
    updated_points = sum(len(ids) for ids in updates.values())
    fields_filled = sum(len(dict(key)) * len(ids) for key, ids in updates.items())
    if apply:
        for key, ids in updates.items():
            payload = dict(key)
            for index in range(0, len(ids), 300):
                client.set_payload(name, payload=payload,
                                   points=ids[index:index + 300], wait=True)
    return {"exists": True, "scanned": scanned, "drug_points": drug_points,
            "updated_points": updated_points, "fields_filled": fields_filled}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--collections", default=f"{COLLECTION},{AUTHORITY_COLLECTION}")
    args = parser.parse_args()
    client = qdrant()
    report = {"mode": "dry-run" if args.dry_run else "apply", "collections": {}}
    for name in [item.strip() for item in args.collections.split(",") if item.strip()]:
        report["collections"][name] = scan_collection(client, name, not args.dry_run)
    report["total_updated"] = sum(item["updated_points"]
                                  for item in report["collections"].values())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
