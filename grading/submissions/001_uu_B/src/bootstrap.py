"""方案 B 容器引导：等待 MongoDB/Qdrant/Ollama → 入库切块向量化 → 题库。幂等。"""
from __future__ import annotations

import json
import os
import sys
import time

from config import COLLECTION, EMBED_MODEL, MONGO_URI, OLLAMA_URL, QDRANT_URL


def hot_data_ready() -> tuple[bool, str]:
    """热启动快速通道：原始库与向量集合都已就绪时返回 True，跳过重复入库/向量化。"""
    from pymongo import MongoClient
    from qdrant_client import QdrantClient
    from config import AUTHORITY_COLLECTION, MONGO_DB

    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
    try:
        raw_n = client[MONGO_DB].raw_docs.estimated_document_count()
    finally:
        client.close()
    qc = QdrantClient(url=QDRANT_URL, timeout=5)
    total = 0
    for name in (COLLECTION, AUTHORITY_COLLECTION):
        try:
            total += qc.get_collection(name).points_count or 0
        except Exception:
            continue
    ok = raw_n >= 10000 and total >= 10000
    return ok, f"raw={raw_n}, points={total}"


def wait_for(fn, name: str, timeout: int = 300):
    start = time.time()
    while time.time() - start < timeout:
        try:
            fn()
            print(f"[bootstrap] {name} ready", flush=True)
            return
        except Exception as exc:
            print(f"[bootstrap] waiting {name}: {exc}", flush=True)
            time.sleep(3)
    raise RuntimeError(f"{name} not ready")


def main() -> int:
    import httpx
    from pymongo import MongoClient
    from qdrant_client import QdrantClient

    def ping_mongo():
        c = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000)
        c.admin.command("ping")
        c.close()

    def ping_qdrant():
        QdrantClient(url=QDRANT_URL, timeout=5).get_collections()

    def ping_ollama():
        with httpx.Client(timeout=5) as c:
            tags = c.get(f"{OLLAMA_URL}/api/tags").json()
        names = [m.get("name", "") for m in tags.get("models", [])]
        if not any(EMBED_MODEL.split(":")[0] in n for n in names):
            raise RuntimeError(f"model {EMBED_MODEL} not pulled")

    wait_for(ping_mongo, "mongodb")
    wait_for(ping_qdrant, "qdrant")

    ready, detail = hot_data_ready()
    if ready:
        wait_for(ping_ollama, "ollama/" + EMBED_MODEL, timeout=600)
        print(f"[bootstrap] 数据已就绪（{detail}），跳过入库/向量化", flush=True)
        from config import KB_USE_AUTHORITY
        if KB_USE_AUTHORITY:
            from kb.authority import ingest as ingest_authority
            print("[bootstrap] authority", json.dumps(ingest_authority(), ensure_ascii=False), flush=True)
        return 0

    wait_for(ping_ollama, "ollama/" + EMBED_MODEL, timeout=600)

    from config import RAW_CORPUS
    if not RAW_CORPUS.exists():
        from corpus_gen import generate
        generate()
    from ingest import ingest

    from config import KB_USE_AUTHORITY
    # 教学语料必须向量化，否则全新机器上容器只有权威点，教学问句无法检索
    # reuse_legacy：复用历史卷中未写 embedding_model 标记的点，避免每次启动全量重算
    result = ingest(reuse_legacy=True)
    if KB_USE_AUTHORITY:
        from kb.authority import ingest as ingest_authority
        result["authority"] = ingest_authority()
    print("[bootstrap] ingest", json.dumps(result, ensure_ascii=False), flush=True)

    from kb.sync import build_question_bank
    bank = build_question_bank()
    print(f"[bootstrap] question bank {len(bank)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
