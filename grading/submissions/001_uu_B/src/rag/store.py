"""MongoDB / Qdrant 客户端与集合初始化（所有模块共用）。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from config import (
    COLLECTION, EMBED_DIM, MONGO_DB, MONGO_URI, QDRANT_API_KEY, QDRANT_LOCAL_PATH, QDRANT_URL,
)


@lru_cache(maxsize=1)
def mongo():
    from pymongo import MongoClient
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
    client.admin.command("ping")
    return client[MONGO_DB]


@lru_cache(maxsize=1)
def qdrant():
    from qdrant_client import QdrantClient
    if QDRANT_LOCAL_PATH:
        Path(QDRANT_LOCAL_PATH).mkdir(parents=True, exist_ok=True)
        return QdrantClient(path=QDRANT_LOCAL_PATH)
    return QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY or None, timeout=30)


def ensure_collection(size: int | None = None) -> None:
    from qdrant_client.http import models as qm
    client = qdrant()
    if not client.collection_exists(COLLECTION):
        client.create_collection(
            collection_name=COLLECTION,
            vectors_config=qm.VectorParams(size=size or EMBED_DIM, distance=qm.Distance.COSINE),
        )
    info = client.get_collection(COLLECTION)
    vectors = info.config.params.vectors
    if not isinstance(vectors, qm.VectorParams) or vectors.size != (size or EMBED_DIM) or vectors.distance != qm.Distance.COSINE:
        raise ValueError("已有集合维度或距离不匹配，请用新COLLECTION重建索引，保留旧集合以便回滚")
    try:
        client.create_payload_index(COLLECTION, "entities", qm.PayloadSchemaType.KEYWORD)
        client.create_payload_index(COLLECTION, "doc_id", qm.PayloadSchemaType.KEYWORD)
    except Exception:
        pass


def stats() -> dict:
    from config import KB_USE_AUTHORITY, AUTHORITY_COLLECTION
    collection = COLLECTION
    out = {"mongo": False, "qdrant": False, "points": 0, "raw_docs": 0, "clean_docs": 0}
    try:
        db = mongo()
        out["mongo"] = db.command("ping").get("ok") == 1
        out["raw_docs"] = db.raw_docs.count_documents({})
        out["clean_docs"] = db.clean_docs.count_documents({})
    except Exception:
        pass
    try:
        client = qdrant()
        out["qdrant"] = client.collection_exists(collection)
        if out["qdrant"]:
            out["points"] = client.count(collection, exact=True).count
        # 权威小集合单独计数，前端主指标展示问答用的教学集合向量点
        if KB_USE_AUTHORITY and client.collection_exists(AUTHORITY_COLLECTION):
            out["authority_points"] = client.count(AUTHORITY_COLLECTION, exact=True).count
        else:
            out["authority_points"] = 0
        out["legacy_points"] = 0
    except Exception:
        pass
    return out
