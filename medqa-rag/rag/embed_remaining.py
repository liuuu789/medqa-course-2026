"""补齐 chunks.jsonl 中尚未写入 Qdrant 的切块（已有向量直接跳过）。

用于主 ingest 被中断后的续跑：不走清洗流程，只对缺向量的切块做嵌入与 upsert。

用法（容器内，建议单并发，实测 4 并发反而更慢）：
    docker compose -p medqa_b exec -T -e EMBED_CONCURRENCY=1 -e EMBED_BATCH=16 api python rag/embed_remaining.py
"""
from __future__ import annotations

import json
import time
import uuid

from qdrant_client.http import models as qm

from config import CHUNKS_FILE, COLLECTION, LOG_DIR
from rag.embed import embed_documents, probe
from rag.ingest import REQUIRED_PAYLOAD_FIELDS, enrich_chunk
from rag.store import ensure_collection, qdrant


def _existing_ids(client) -> set[str]:
    """一次滚动拿到全部已有点 id，避免逐批 retrieve。"""
    ids: set[str] = set()
    offset = None
    while True:
        points, offset = client.scroll(COLLECTION, limit=1000, offset=offset,
                                      with_payload=False, with_vectors=False)
        ids.update(str(point.id) for point in points)
        if offset is None:
            return ids


def main() -> int:
    info = probe()
    ensure_collection(info["dim"])
    client = qdrant()
    existing = _existing_ids(client)

    items = []
    seen: set[str] = set()
    with CHUNKS_FILE.open(encoding="utf-8") as fp:
        for line in fp:
            if not line.strip():
                continue
            chunk = enrich_chunk(json.loads(line))
            if chunk["chunk_id"] in seen or not all(field in chunk for field in REQUIRED_PAYLOAD_FIELDS):
                continue
            seen.add(chunk["chunk_id"])
            items.append(chunk)
    pending = [chunk for chunk in items
               if str(uuid.uuid5(uuid.NAMESPACE_URL, chunk["chunk_id"])) not in existing]

    total = len(pending)
    done = 0
    for start in range(0, total, 256):
        batch = pending[start:start + 256]
        vectors = embed_documents([chunk["text"] for chunk in batch])
        points = [qm.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, chunk["chunk_id"])),
                                 vector=vector,
                                 payload={**chunk, "embedding_model": info["model"]})
                  for chunk, vector in zip(batch, vectors)]
        client.upsert(COLLECTION, points=points, wait=False)
        done += len(points)
        progress = {"embedded": done, "total": total, "percent": round(done / total * 100, 1),
                    "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
        (LOG_DIR / "embed_remaining.json").write_text(json.dumps(progress), encoding="utf-8")

    points = client.count(COLLECTION, exact=True).count
    print(json.dumps({"pending": total, "embedded": done, "points_in_qdrant": points}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
