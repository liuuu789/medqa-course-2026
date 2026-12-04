"""容器首次启动引导：等待依赖 → 入库清洗 → 建图 → 训练 → 题库。

可重复执行（幂等）：已存在的 raw 文档不覆盖，图节点 MERGE，模型存在则跳过训练。
"""
from __future__ import annotations

import json
import os
import sys
import time

from config import MODEL_PATH, NEO4J_URI, MONGO_URI, NEO4J_USER, NEO4J_PASSWORD, SKIP_TRAIN


def hot_data_ready() -> tuple[bool, str]:
    """热启动快速通道：原始库、图谱、题库、模型都齐备时返回 True，跳过重复重建。"""
    from pymongo import MongoClient
    from neo4j import GraphDatabase
    from config import MONGO_DB, QUESTION_BANK

    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000)
    try:
        raw_n = client[MONGO_DB].raw_kb.estimated_document_count()
    finally:
        client.close()
    drv = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    try:
        with drv.session() as s:
            node_n = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
    finally:
        drv.close()
    ok = raw_n >= 10000 and node_n >= 700 and QUESTION_BANK.exists() and MODEL_PATH.exists()
    return ok, f"raw={raw_n}, nodes={node_n}"


def wait_for(fn, name: str, timeout: int = 180):
    start = time.time()
    while time.time() - start < timeout:
        try:
            fn()
            print(f"[bootstrap] {name} ready", flush=True)
            return
        except Exception as exc:
            print(f"[bootstrap] waiting {name}: {exc}", flush=True)
            time.sleep(3)
    raise RuntimeError(f"{name} not ready in {timeout}s")


def main() -> int:
    from pymongo import MongoClient
    from neo4j import GraphDatabase

    def ping_mongo():
        c = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000)
        c.admin.command("ping")
        c.close()

    def ping_neo4j():
        d = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
        d.verify_connectivity()
        d.close()

    wait_for(ping_mongo, "mongodb")
    wait_for(ping_neo4j, "neo4j")

    ready, detail = hot_data_ready()
    if ready:
        print(f"[bootstrap] 数据已就绪（{detail}），跳过入库/建图/训练", flush=True)
        from config import KB_USE_AUTHORITY
        if KB_USE_AUTHORITY:
            from kb.authority import ingest as ingest_authority
            print("[bootstrap] authority", json.dumps(ingest_authority(), ensure_ascii=False), flush=True)
        return 0

    from config import RAW_CORPUS
    if not RAW_CORPUS.exists():
        from corpus_gen import generate
        generate()
    from ingest import ingest
    stats = ingest()
    print("[bootstrap] ingest", json.dumps(stats, ensure_ascii=False), flush=True)

    from build_graph import build
    graph_stats = build()
    print("[bootstrap] graph", json.dumps({k: graph_stats[k] for k in ("new_nodes", "new_relationships")}), flush=True)

    if not SKIP_TRAIN and not MODEL_PATH.exists():
        from train import train
        print("[bootstrap] training...", flush=True)
        metrics = train()
        print("[bootstrap] metrics", json.dumps(metrics, ensure_ascii=False), flush=True)
    else:
        from kb.question_bank import build_and_save
        bank = build_and_save()
        print(f"[bootstrap] skip train, question bank {len(bank)}", flush=True)
    from config import KB_USE_AUTHORITY
    if KB_USE_AUTHORITY:
        from kb.authority import ingest as ingest_authority
        print("[bootstrap] authority", json.dumps(ingest_authority(), ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
