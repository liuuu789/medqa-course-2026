"""统一修正 med_docs 的 is_teaching 标记。

背景：教学模拟语料来自模板合成，但部分切块带了 PubMed/丁香园等真实链接，
被 clean_db 误判成权威语料，导致“脚气”这类问题把合成的“手足癣-药品专题”当成权威证据。
规则：只有 section=药品档案（人工整理的权威药品档案）算权威，其余一律教学。
"""
from __future__ import annotations

from qdrant_client.http import models as qm

from config import AUTHORITY_COLLECTION, COLLECTION
from rag.store import qdrant


def main() -> int:
    client = qdrant()
    counts = {"to_teaching": 0, "to_authority": 0}
    offset = None
    while True:
        points, offset = client.scroll(COLLECTION, limit=512, offset=offset,
                                       with_payload=["section", "is_teaching"])
        teaching_ids, authority_ids = [], []
        for point in points:
            payload = point.payload or {}
            is_authority = payload.get("section") == "药品档案"
            if is_authority and payload.get("is_teaching") is not False:
                authority_ids.append(point.id)
            elif not is_authority and payload.get("is_teaching") is not True:
                teaching_ids.append(point.id)
        if teaching_ids:
            client.set_payload(COLLECTION, payload={"is_teaching": True}, points=teaching_ids, wait=False)
            counts["to_teaching"] += len(teaching_ids)
        if authority_ids:
            client.set_payload(COLLECTION, payload={"is_teaching": False}, points=authority_ids, wait=False)
            counts["to_authority"] += len(authority_ids)
        if offset is None:
            break
    # 权威集合全部是官方来源抓取，缺字段的统一置 False，避免被教学过滤误伤
    offset = None
    fixed = 0
    while True:
        points, offset = client.scroll(AUTHORITY_COLLECTION, limit=512, offset=offset,
                                       with_payload=["is_teaching"])
        ids = [p.id for p in points if (p.payload or {}).get("is_teaching") is not False]
        if ids:
            client.set_payload(AUTHORITY_COLLECTION, payload={"is_teaching": False}, points=ids, wait=False)
            fixed += len(ids)
        if offset is None:
            break
    counts["authority_collection_fixed"] = fixed
    print(counts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
