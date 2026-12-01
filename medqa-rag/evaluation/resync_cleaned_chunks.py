# -*- coding: utf-8 -*-
"""把清洗修正（review_status=cleaned_contraindication）同步进 Qdrant 检索层。

策略（遵循第三十轮「复用已有向量」经验，避免重嵌 3 千+ 块拖垮 Ollama）：
  1. 读 clean_docs.jsonl 中每个 doc_id 的最新修正记录；
  2. make_chunks 重新切块，块向量优先复用同 doc 同 section 的旧点向量；
  3. 新 chunk_id upsert（text/payload 为修正后内容）；
  4. 未被覆盖的旧点 set_payload active=false / review_status=superseded_cleaned（软删，不删数据）。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from qdrant_client.http import models as qm  # noqa: E402
from ingest import make_chunks  # noqa: E402
from rag.store import qdrant  # noqa: E402
from config import COLLECTION  # noqa: E402

JSONL = Path(__file__).resolve().parent.parent / "data" / "corpus" / "clean_docs.jsonl"


def main() -> None:
    latest: dict[str, dict] = {}
    with JSONL.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                record = json.loads(line)
                latest[record.get("doc_id", "")] = record
    targets = [r for r in latest.values()
               if r.get("review_status") == "cleaned_contraindication"]
    print(f"待同步修正 doc 数: {len(targets)}")
    client = qdrant()
    done = 0
    for record in targets:
        doc_id = record["doc_id"]
        chunks = make_chunks(record)
        old_points, _ = client.scroll(
            COLLECTION,
            scroll_filter=qm.Filter(must=[qm.FieldCondition(
                key="doc_id", match=qm.MatchValue(value=doc_id))]),
            limit=50, with_payload=True, with_vectors=True)
        old_vecs = {}
        for p in old_points:
            old_vecs.setdefault((p.payload or {}).get("section", ""), p.vector)
        fallback = next(iter(old_vecs.values()), None)
        new_ids = {c["chunk_id"] for c in chunks}
        points = []
        for chunk in chunks:
            vector = old_vecs.get(chunk.get("section", ""), fallback)
            if vector is None:  # 全新 section 才走嵌入
                from rag.embed import embed_documents
                vector = embed_documents([chunk["text"]])[0]
            payload = {k: v for k, v in chunk.items() if k != "chunk_id"}
            payload.update({"review_status": "cleaned_contraindication",
                            "clean_note": record.get("clean_note", ""), "active": True})
            points.append(qm.PointStruct(id=chunk["chunk_id"], vector=vector, payload=payload))
        client.upsert(COLLECTION, points=points)
        stale = [p.id for p in old_points if p.id not in new_ids]
        if stale:
            client.set_payload(
                COLLECTION,
                payload={"active": False, "review_status": "superseded_cleaned"},
                points=stale)
        done += 1
        if done % 50 == 0 or done == len(targets):
            print(f"  进度 {done}/{len(targets)}")
    print(f"完成：{len(targets)} docs 已同步，旧块已软删标记")


if __name__ == "__main__":
    main()
