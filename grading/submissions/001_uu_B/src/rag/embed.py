"""Ollama 向量化：bge-m3/qwen3-embedding 通用 /api/embed 接口，批量 + 重试。"""
from __future__ import annotations

import re
import time
import atexit
from collections import OrderedDict
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor

import httpx

from config import EMBED_BATCH, EMBED_MODEL, OLLAMA_URL, EMBED_DIM, EMBED_CONCURRENCY, EMBED_TIMEOUT

QUERY_PREFIX = "Instruct: 给定医药问题，检索能回答该问题的科普或说明书段落\nQuery: "
# 查询向量 LRU 缓存：演示题与重复问句直接命中，避免重复走 0.6B 推理
_QUERY_CACHE: "OrderedDict[str, list[float]]" = OrderedDict()
_QUERY_CACHE_MAX = 512


@lru_cache(maxsize=1)
def embed_client():
    client = httpx.Client(timeout=EMBED_TIMEOUT)
    atexit.register(client.close)
    return client


def embed_batch(texts: list[str], retries: int = 3) -> list[list[float]]:
    last_error = None
    for attempt in range(retries):
        try:
            resp = embed_client().post(f"{OLLAMA_URL}/api/embed",
                                       json={"model": EMBED_MODEL, "input": texts,
                                             "truncate": True, "keep_alive": "24h"})
            resp.raise_for_status()
            data = resp.json()
            embeddings = data.get("embeddings") or []
            if len(embeddings) != len(texts):
                raise RuntimeError(f"embedding count mismatch {len(embeddings)} != {len(texts)}")
            if any(len(vector) != EMBED_DIM for vector in embeddings):
                raise RuntimeError("embedding dimension mismatch")
            return embeddings
        except Exception as exc:
            last_error = type(exc).__name__
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"ollama embed failed: {last_error}")


def embed_documents(texts: list[str]) -> list[list[float]]:
    batches = [texts[i:i + EMBED_BATCH] for i in range(0, len(texts), EMBED_BATCH)]
    if EMBED_CONCURRENCY == 1 or len(batches) < 2:
        return [vector for batch in batches for vector in embed_batch(batch)]
    # map保持输入顺序，防止并发完成顺序打乱向量与payload对应关系。
    with ThreadPoolExecutor(max_workers=EMBED_CONCURRENCY) as pool:
        return [vector for batch in pool.map(embed_batch, batches) for vector in batch]


def embed_query(text: str) -> list[float]:
    key = re.sub(r"\s+", " ", str(text or "")).strip()
    cached = _QUERY_CACHE.get(key)
    if cached is not None:
        _QUERY_CACHE.move_to_end(key)
        return cached
    vector = embed_batch([QUERY_PREFIX + key])[0]
    _QUERY_CACHE[key] = vector
    if len(_QUERY_CACHE) > _QUERY_CACHE_MAX:
        _QUERY_CACHE.popitem(last=False)
    return vector


def prewarm_queries(questions: list[str]) -> int:
    """启动后台预热常用问句向量，缓存命中时 embed 段接近 0ms。"""
    warmed = 0
    for question in questions:
        for _ in range(2):
            try:
                embed_query(question)
                warmed += 1
                break
            except Exception:  # noqa: BLE001
                # 容器刚启动时 Ollama 可能尚未就绪，退避后重试一次
                time.sleep(1.5)
    return warmed


def probe() -> dict:
    vec = embed_batch(["测试"])
    return {"model": EMBED_MODEL, "dim": len(vec[0]), "ok": True}
