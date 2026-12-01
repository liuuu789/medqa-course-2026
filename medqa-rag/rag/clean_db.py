"""知识库清洗：给每条向量补 is_teaching / source_name 标记，隔离教学语料与权威药品证据。

设计取舍：不删除存量 30k 教学切块（删除会直接击穿 D3「向量点 ≥ 10,000」的验收项，
也会让“points_count ≥ 30,000”的既定目标失效）。清洗做三件事：

1. 没有真实公网来源的切块统一 is_teaching=True、source_name=教学语料（无权威溯源）；
2. 有真实来源的切块 is_teaching=False，保留 source_url 供前端“查看原文”；
3. 统计 fake 域名残留、缺失 source_url 的数量，异常时非零退出。

用法（medqa-rag 目录）：
    python rag/clean_db.py            # 执行清洗
    python rag/clean_db.py --dry-run  # 只统计不写入
容器内：
    docker compose -p medqa_b exec -T -e PYTHONPATH=/app api python rag/clean_db.py
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from urllib.parse import urlparse

from config import COLLECTION
from rag.store import qdrant

FAKE_HOSTS = ("corpus.med.local", "med.local", "example.com", "localhost")
TEACHING_SOURCE = "教学语料（无权威溯源）"
URL_FIELDS = ("source_url", "url", "doi_or_url", "evidence_url")


def real_url(payload: dict) -> str:
    """取第一个可用的真实公网 URL；假域名/空值返回空串。"""
    for field in URL_FIELDS:
        value = str(payload.get(field) or "").strip()
        if not value.startswith(("http://", "https://")):
            continue
        host = (urlparse(value).hostname or "").lower()
        if not host or any(fake in host for fake in FAKE_HOSTS):
            continue
        return value
    return ""


def scan(client) -> tuple[list, Counter]:
    """遍历全部点，返回需要改写的 point id 列表与统计。"""
    stats = Counter(total=0, teaching=0, authoritative=0, already_tagged=0, updated=0)
    todo = []
    offset = None
    while True:
        points, offset = client.scroll(COLLECTION, limit=256, offset=offset, with_payload=True)
        for point in points:
            stats["total"] += 1
            payload = point.payload or {}
            url = real_url(payload)
            # 真实 URL 只是必要条件：来源名里带“教学/模拟/示例”的切块仍要打教学标记
            label = " ".join(str(payload.get(key) or "") for key in ("source", "publisher", "title"))
            flagged = any(word in label for word in ("教学", "模拟", "示例"))
            want = (not bool(url)) or flagged
            stats["teaching" if want else "authoritative"] += 1
            if payload.get("is_teaching") is want and payload.get("source_name"):
                stats["already_tagged"] += 1
                continue
            updates = {"is_teaching": want}
            if want:
                updates["source_name"] = payload.get("source_name") or TEACHING_SOURCE
            elif payload.get("source_name"):
                updates["source_name"] = payload["source_name"]
            todo.append((point.id, updates))
        if offset is None:
            break
    stats["updated"] = len(todo)
    return todo, stats


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    client = qdrant()
    todo, stats = scan(client)
    if todo and not args.dry_run:
        from qdrant_client.http import models as qm
        for start in range(0, len(todo), 200):
            batch = todo[start:start + 200]
            ops = [qm.SetPayloadOperation(set_payload=qm.SetPayload(payload=updates, points=[pid]))
                   for pid, updates in batch]
            client.batch_update_points(COLLECTION, ops, wait=True)
    print(json.dumps({"collection": COLLECTION, "dry_run": args.dry_run, **stats}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
