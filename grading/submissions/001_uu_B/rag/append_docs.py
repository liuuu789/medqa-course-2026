"""增量补录教学文档：只对新文档做清洗/切块/向量化，避免全量 ingest 的分钟级清洗开销。

用法（medqa-rag 容器内，需先确保主 ingest 已退出）：
    docker compose -p medqa_b exec -T -e PYTHONPATH=/app api python rag/append_docs.py --target-points 30500
"""
from __future__ import annotations

import argparse
import json
import os
import sys

# 以 python rag/append_docs.py 运行时 sys.path[0] 是 /app/rag，
# 会命中同名的 rag/ingest.py，这里把项目根目录提到最前，确保导入根级 ingest。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pymongo import UpdateOne

from clean import clean_document
from config import CHUNKS_FILE, CLEAN_CORPUS, COLLECTION, RAW_CORPUS
from corpus_gen import DEPARTMENTS, _pick
from ingest import index_chunks, make_chunks
from rag.expand_corpus import DRUG_ASPECTS, _record
from rag.store import mongo, qdrant

EXTRA_QA = 3
EXTRA_DRUG_INDEX = (8, 9)


def _build_docs(existing_ids: set[str]) -> list[dict]:
    """补两类文档：第 9/10 个药品的专题 + 每个疾病 3 条问答。"""
    docs: list[dict] = []
    for dept, info in DEPARTMENTS.items():
        for disease in info["diseases"]:
            symptoms = _pick(info["symptoms"], disease + "s", 5)
            checks = _pick(info["checks"], disease + "c", 3)
            drugs = info["drugs"]
            for idx in EXTRA_DRUG_INDEX:
                if idx >= len(drugs):
                    continue
                drug = drugs[idx]
                for aspect, template in DRUG_ASPECTS:
                    docs.append(_record(dept, disease, f"药品专题·{aspect}",
                                        template.format(drug=drug, disease=disease),
                                        symptoms, drugs, checks, f"{aspect}-extra{idx}", drug=drug))
            for q in range(EXTRA_QA):
                question = f"{disease}第{q + 20}问：{drugs[0]}治疗{disease}的注意事项有哪些？"
                answer = (f"应在医生或药师指导下使用{drugs[0]}，关注{'、'.join(symptoms[:2])}等表现，"
                          "特殊人群慎用，症状加重及时就医。")
                docs.append(_record(dept, disease, "患者问答", question + answer,
                                    symptoms, drugs, checks, f"qa_extra{q}"))
    return [doc for doc in docs if doc["doc_id"] not in existing_ids]


def _append_jsonl(path, records: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as fp:
        for record in records:
            fp.write(json.dumps(record, ensure_ascii=False) + "\n")


def _sync_mongo(records: list[dict], key: str, collection: str) -> int:
    """按主键幂等补写，避免与已有文档冲突。"""
    db = mongo()
    if not records:
        return 0
    db[collection].bulk_write(
        [UpdateOne({key: record[key]}, {"$setOnInsert": record}, upsert=True) for record in records],
        ordered=False)
    return len(records)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target-points", type=int, default=30200)
    args = parser.parse_args()

    current = qdrant().count(COLLECTION, exact=True).count
    if current >= args.target_points:
        print(json.dumps({"skip": True, "points": current}))
        return 0

    existing = set()
    with RAW_CORPUS.open(encoding="utf-8") as fp:
        for line in fp:
            if line.strip():
                existing.add(json.loads(line).get("doc_id"))
    # 每篇文档约 1 个切块，按缺口截断，避免多余向量化
    need = max(0, args.target_points - current)
    docs = _build_docs(existing)[:need + 20]
    clean_records = [clean_document(doc) for doc in docs]
    chunks = [chunk for record in clean_records for chunk in make_chunks(record)]

    _append_jsonl(RAW_CORPUS, docs)
    _append_jsonl(CLEAN_CORPUS, clean_records)
    _append_jsonl(CHUNKS_FILE, chunks)

    stats: dict = {"incremental": True, "new_docs": len(docs), "new_chunks": len(chunks)}
    stats["raw_synced"] = _sync_mongo(docs, "doc_id", "raw_docs")
    stats["clean_synced"] = _sync_mongo(clean_records, "doc_id", "clean_docs")
    stats["chunks_synced"] = _sync_mongo(chunks, "chunk_id", "chunk_kb")
    index_chunks(chunks, stats)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
