"""方案 B 入库：MongoDB 原始/清洗永久保留 → 切块 → Ollama 向量化 → Qdrant。

用法：
    python ingest.py [--limit N] [--skip-embed]
原始语料 data/corpus/raw_docs.jsonl，清洗结果 data/corpus/clean_docs.jsonl，切块 chunks.jsonl，均永久保留。
"""
from __future__ import annotations

import argparse
import os
from tempfile import TemporaryDirectory
import hashlib
import json
import logging
import time
import uuid
from pathlib import Path

from clean import clean_document
from retention import Retention
from config import (
    CHUNK_OVERLAP, CHUNK_SIZE, CHUNKS_FILE, CLEAN_CORPUS, COLLECTION, CORPUS_DIR, DICT_PATH, EMBED_DIM,
    INBOX_DIR, LOG_DIR, MARKDOWN_DIR, RAW_CORPUS,
)
from rag.embed import embed_documents, probe
from rag.ingest import (REQUIRED_PAYLOAD_FIELDS, MISSING, enrich_chunk, inbox_drug_chunks,
                        markdown_chunks, payload_metadata)
from rag.store import ensure_collection, mongo, qdrant

logger = logging.getLogger("rag_ingest")
if not logger.handlers:
    fh = logging.FileHandler(LOG_DIR / "ingest.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    logger.setLevel(logging.INFO)

SECTION_TEXT = {
    "概述": lambda r: r.get("desc", ""),
    "症状表现": lambda r: "症状包括：" + "、".join(r.get("symptom", [])) + "。",
    "推荐药物": lambda r: "常用药物：" + "、".join(r.get("drug", [])) + "。",
    "相关检查": lambda r: "常用检查：" + "、".join(r.get("check", [])) + "。",
    "预防措施": lambda r: "预防措施：" + "、".join(r.get("prevent", [])) + "。",
    "并发症": lambda r: "可能并发症：" + "、".join(r.get("complication", [])) + "。",
    "治疗方案": lambda r: "治疗方案：" + (r.get("plan") or ""),
    "治疗周期": lambda r: "治疗周期：" + (r.get("cycle") or ""),
    "药物相互作用": lambda r: "药物相互作用：" + (r.get("interaction") or ""),
    "可能疾病": lambda r: (r.get("desc") or "") + " 相关症状：" + "、".join(r.get("symptom", [])[:4]),
    "饮食护理": lambda r: "饮食护理：" + (r.get("diet") or ""),
    "高危人群": lambda r: "高危人群：" + (r.get("population") or ""),
    "随访复查": lambda r: "随访复查：" + "；".join(r.get("followup", [])),
    "指南摘要": lambda r: "指南摘要：" + (r.get("plan") or r.get("desc") or ""),
    "患者问答": lambda r: (r.get("desc") or "") + " 用药：" + "、".join(r.get("drug", [])[:3]),
}


def iter_raw(limit: int = 0):
    with RAW_CORPUS.open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if limit and i >= limit:
                break
            if line.strip():
                yield json.loads(line)


def make_chunks(record: dict) -> list[dict]:
    name = record.get("name", "")
    base = SECTION_TEXT.get(record.get("section"), SECTION_TEXT["概述"])(record)
    text = f"{name}｜{record.get('section', '')}｜{base}".strip("｜ ")
    if not text or len(text) < 6:
        text = f"{name}（{record.get('dept', '')}）{record.get('desc', '')}"
    if len(text) <= CHUNK_SIZE:
        pieces = [text]
    else:
        step = max(50, CHUNK_SIZE - CHUNK_OVERLAP)
        pieces = [text[i:i + CHUNK_SIZE] for i in range(0, len(text), step)]
    entities = [name] + record.get("drug", []) + record.get("symptom", []) + record.get("check", [])
    entities = sorted({e for e in entities if e})
    chunks = []
    for piece in pieces:
        chunk_id = hashlib.sha256((record.get("doc_id", "") + record.get("section", "") + piece)
                                  .encode("utf-8")).hexdigest()[:32]
        chunks.append({
            "chunk_id": chunk_id,
            "doc_id": record.get("doc_id", ""),
            "text": piece,
            "section": record.get("section", ""),
            "title": record.get("title", ""),
            "source": record.get("source", ""),
            "url": record.get("url", ""),
            "date": record.get("date", ""),
            "entities": entities,
            "content_hash": hashlib.sha256(piece.encode("utf-8")).hexdigest()[:16],
            # 溯源必填元数据：作者/年份缺失填“未知”，命中发明/历史/发现写入 origin_story
            **payload_metadata(source=record.get("source"), author=record.get("author"),
                               published=record.get("date") or record.get("published_at"),
                               url=record.get("url") or record.get("doi_or_url"),
                               section=record.get("section"), text=piece),
        })
    return chunks


def build_dict(records: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for rec in records:
        for field, typ in (("name", "Disease"), ("drug", "Drug"), ("symptom", "Symptom"), ("check", "Check")):
            values = rec.get(field)
            values = values if isinstance(values, list) else [values]
            for value in values:
                if value:
                    out.setdefault(str(value), {"type": typ})
    return dict(sorted(out.items(), key=lambda kv: -len(kv[0])))


def ingest(limit: int = 0, skip_embed: bool = False, offline: bool = False,
           reuse_legacy: bool = False) -> dict:
    db = None
    if not offline:
        db = mongo()
        db.raw_docs.create_index("doc_id", unique=True)
        db.clean_docs.create_index("doc_id", unique=True)
        db.chunk_kb.create_index("chunk_id", unique=True)

    raw_inserted = raw_existing = clean_count = 0
    md_docs = md_chunks = 0
    inbox_docs = inbox_chunks = 0
    all_chunks: list[dict] = []
    clean_records: list[dict] = []
    with Retention(db) as archive, TemporaryDirectory(dir=CORPUS_DIR) as temp_dir:
        clean_file_path = Path(temp_dir) / CLEAN_CORPUS.name
        chunk_file_path = Path(temp_dir) / CHUNKS_FILE.name
        archive.preserve_previous()
        with (
            clean_file_path.open("w", encoding="utf-8") as clean_file,
            chunk_file_path.open("w", encoding="utf-8") as chunk_file,
        ):
            for raw in iter_raw(limit):
                archive.save("raw", raw)
                if not raw.get("doc_id"):
                    continue
                if db is not None:
                    res = db.raw_docs.update_one({"doc_id": raw["doc_id"]}, {"$setOnInsert": raw}, upsert=True)
                    raw_inserted += int(res.upserted_id is not None)
                    raw_existing += int(res.upserted_id is None)
                else:
                    raw_inserted += 1
                record = clean_document(raw)
                archive.save("clean", record)
                clean_file.write(json.dumps(record, ensure_ascii=False) + "\n")
                if db is not None:
                    db.clean_docs.update_one({"doc_id": record["doc_id"]}, {"$set": record}, upsert=True)
                clean_count += 1
                clean_records.append(record)
                for chunk in make_chunks(record):
                    chunk_file.write(json.dumps(chunk, ensure_ascii=False) + "\n")
                    all_chunks.append(chunk)
            # Markdown 数据源：Front Matter 提供来源/作者/年份/链接，标题切章节
            for md_path in sorted(MARKDOWN_DIR.glob("*.md")) if MARKDOWN_DIR.exists() else []:
                md_docs += 1
                for chunk in markdown_chunks(md_path):
                    chunk_file.write(json.dumps(chunk, ensure_ascii=False) + "\n")
                    all_chunks.append(chunk)
                    md_chunks += 1
            # 药品档案：data/inbox/*.drug.json 与 *.drug.md，解析 8 个溯源字段写入 payload
            drug_chunks, inbox_docs = inbox_drug_chunks(INBOX_DIR)
            for chunk in drug_chunks:
                chunk_file.write(json.dumps(chunk, ensure_ascii=False) + "\n")
                all_chunks.append(chunk)
            inbox_chunks = len(drug_chunks)
        if not limit:
            os.replace(clean_file_path, CLEAN_CORPUS)
            os.replace(chunk_file_path, CHUNKS_FILE)

    # 切块入库（Mongo 留档，Qdrant 向量化）
    unique = {c["chunk_id"]: c for c in all_chunks}
    if db is not None:
        for c in unique.values():
            db.chunk_kb.update_one({"chunk_id": c["chunk_id"]}, {"$set": c}, upsert=True)

    if not limit:
        dictionary = build_dict(clean_records)
        # 药品档案里的药名补进词典，保证提问时能识别为 Drug 实体
        for chunk in all_chunks:
            name = chunk.get("drug_name")
            if name and name != MISSING:
                dictionary.setdefault(name, {"type": "Drug"})
        DICT_PATH.write_text(json.dumps(dict(sorted(dictionary.items(), key=lambda kv: -len(kv[0]))),
                                        ensure_ascii=False, indent=2), encoding="utf-8")
    stats = {"raw_inserted": raw_inserted, "raw_existing": raw_existing, "clean_docs": clean_count,
             "chunks": len(all_chunks), "unique_chunks": len(unique), "embedded": 0, "embed_dim": 0,
             "markdown_docs": md_docs, "markdown_chunks": md_chunks,
             "inbox_docs": inbox_docs, "inbox_chunks": inbox_chunks}
    if skip_embed or offline:
        stats["note"] = "skip embed" if skip_embed else "offline mode"
        _write_stats(stats)
        return stats

    return index_chunks(list(unique.values()), stats, reuse_legacy)


def ingest_inbox(offline: bool = False) -> dict:
    """只增量解析 data/inbox 药品档案：合并 chunks.jsonl、补 Mongo/词典、写 Qdrant。"""
    chunks, docs = inbox_drug_chunks(INBOX_DIR)
    stats = ingest_stats()
    stats.pop("progress", None)
    stats.update({"inbox_docs": docs, "inbox_chunks": len(chunks), "embedded": 0})
    if not chunks:
        stats["note"] = "data/inbox 暂无 *.drug.json / *.drug.md"
        _write_stats(stats)
        return stats

    # 按 doc_id 替换同源旧切块，其余语料保持不变
    doc_ids = {chunk["doc_id"] for chunk in chunks}
    existing: list[dict] = []
    if CHUNKS_FILE.exists():
        with CHUNKS_FILE.open(encoding="utf-8") as fp:
            existing = [json.loads(line) for line in fp if line.strip()]
    merged = [chunk for chunk in existing if chunk.get("doc_id") not in doc_ids] + chunks
    # 按 chunk_id 去重后再落盘，保证“切块行数 = 唯一向量点数”，避免历史追加产生重复行
    merged = list({chunk["chunk_id"]: chunk for chunk in merged}.values())
    with CHUNKS_FILE.open("w", encoding="utf-8") as fp:
        for chunk in merged:
            fp.write(json.dumps(chunk, ensure_ascii=False) + "\n")

    db = None
    if not offline:
        db = mongo()
        db.chunk_kb.create_index("chunk_id", unique=True)
        for chunk in chunks:
            db.chunk_kb.update_one({"chunk_id": chunk["chunk_id"]}, {"$set": chunk}, upsert=True)

    # 药名补进词典，保证 pipeline 能识别为 Drug 实体
    dictionary = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
    for chunk in chunks:
        name = chunk.get("drug_name")
        if name and name != MISSING:
            dictionary.setdefault(name, {"type": "Drug"})
    DICT_PATH.write_text(json.dumps(dict(sorted(dictionary.items(), key=lambda kv: -len(kv[0]))),
                                    ensure_ascii=False, indent=2), encoding="utf-8")

    unique = {chunk["chunk_id"]: chunk for chunk in merged}
    stats.update({"chunks": len(merged), "unique_chunks": len(unique)})
    if offline:
        stats["note"] = "offline mode"
        _write_stats(stats)
        return stats
    result = index_chunks(list(unique.values()), stats)
    if not limit:
        # 全量入库后清掉历史版本残留点，保证点数与当前切块集合一致
        try:
            result["pruned_points"] = prune_stale_points(set(unique))
        except Exception as exc:  # noqa: BLE001
            logger.warning("prune stale points failed: %s", type(exc).__name__)
    return result


def prune_stale_points(valid_chunk_ids: set[str]) -> int:
    """删除 Qdrant 中不在当前切块集合里的历史残留点，返回删除数量。"""
    from qdrant_client.http import models as qm

    client = qdrant()
    if not client.collection_exists(COLLECTION):
        return 0
    stale: list = []
    offset = None
    while True:
        points, offset = client.scroll(COLLECTION, limit=512, offset=offset,
                                       with_payload=["chunk_id"], with_vectors=False)
        for point in points:
            chunk_id = str((point.payload or {}).get("chunk_id") or "")
            # 缺少 chunk_id 的历史点无法被引用与去重，也一并清理
            if not chunk_id or chunk_id not in valid_chunk_ids:
                stale.append(point.id)
        if offset is None:
            break
    for start in range(0, len(stale), 512):
        client.delete(COLLECTION, points_selector=qm.PointIdsList(points=stale[start:start + 512]), wait=True)
    return len(stale)


def index_chunks(items: list[dict], stats: dict, reuse_legacy: bool = False) -> dict:
    # 旧切块（--vectors-only）也补必填元数据，再校验后才允许写 Qdrant
    items = [enrich_chunk(chunk) for chunk in items]
    for chunk in items:
        missing = [field for field in REQUIRED_PAYLOAD_FIELDS if field not in chunk]
        if missing:
            raise ValueError(f"切块 {chunk.get('chunk_id')} 缺少 Payload 必填字段: {missing}")
    info = probe()
    if info["dim"] != EMBED_DIM:
        raise ValueError(f"向量维度 {info['dim']} 与配置 {EMBED_DIM} 不一致")
    stats["embed_dim"] = info["dim"]
    ensure_collection(info["dim"])
    from qdrant_client.http import models as qm

    client = qdrant()
    embedded = reused = backfilled = 0
    total = len(items)
    for start in range(0, total, 64):
        batch = items[start:start + 64]
        item_ids = {str(uuid.uuid5(uuid.NAMESPACE_URL, chunk["chunk_id"])): chunk for chunk in batch}
        stale: list[tuple[str, dict]] = []
        for point in client.retrieve(COLLECTION, ids=list(item_ids), with_payload=True):
            payload = point.payload or {}
            chunk = item_ids.get(str(point.id))
            model_matches = payload.get("embedding_model") == info["model"]
            if reuse_legacy and "embedding_model" not in payload:
                model_matches = True
            if chunk and model_matches and payload.get("content_hash") == chunk["content_hash"]:
                del item_ids[str(point.id)]
                reused += 1
                # 向量可复用但旧 Payload 缺溯源字段时只补元数据，不重复向量化
                if any(field not in payload for field in REQUIRED_PAYLOAD_FIELDS):
                    stale.append((str(point.id), chunk))
        if item_ids:
            vectors = embed_documents([chunk["text"] for chunk in item_ids.values()])
            points = [
                qm.PointStruct(id=point_id, vector=vector, payload={**chunk, "embedding_model": info["model"]})
                for (point_id, chunk), vector in zip(item_ids.items(), vectors)
            ]
            client.upsert(COLLECTION, points=points, wait=True)
            embedded += len(points)
        if stale:
            ops = [qm.SetPayloadOperation(set_payload=qm.SetPayload(
                payload={field: chunk[field] for field in
                         (*REQUIRED_PAYLOAD_FIELDS, "origin_story") if field in chunk},
                points=[point_id])) for point_id, chunk in stale]
            client.batch_update_points(COLLECTION, ops, wait=False)
            backfilled += len(ops)
        progress = {"embedded": embedded + reused, "total": total,
                    "percent": round((embedded + reused) / total * 100, 1),
                    "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
        (LOG_DIR / "ingest_progress.json").write_text(json.dumps(progress), encoding="utf-8")
    stats["embedded"] = embedded + reused
    stats["reused"] = reused
    stats["payload_backfilled"] = backfilled
    stats.pop("note", None)
    stats["points_in_qdrant"] = client.count(COLLECTION, exact=True).count
    _write_stats(stats)
    logger.info("ingest done %s", stats)
    return stats


def _write_stats(stats: dict) -> None:
    (CORPUS_DIR / "ingest_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")


def ingest_stats() -> dict:
    path = CORPUS_DIR / "ingest_stats.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    progress = LOG_DIR / "ingest_progress.json"
    if progress.exists():
        data["progress"] = json.loads(progress.read_text(encoding="utf-8"))
    return data


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--skip-embed", action="store_true")
    ap.add_argument("--offline", action="store_true", help="不连 MongoDB/Qdrant，仅落盘清洗与切块")
    ap.add_argument("--vectors-only", action="store_true", help="使用已有切块续建向量")
    ap.add_argument("--inbox", action="store_true", help="只增量解析 data/inbox 药品档案并入库")
    ap.add_argument("--reuse-legacy-vectors", action="store_true", help="确认旧向量使用同一模型后允许复用")
    ap.add_argument("--prune", action="store_true", help="只清理 Qdrant 中不在当前切块文件里的历史残留点")
    args = ap.parse_args()
    if args.reuse_legacy_vectors and not args.vectors_only:
        ap.error("--reuse-legacy-vectors 仅用于 --vectors-only")
    if args.prune:
        with CHUNKS_FILE.open(encoding="utf-8") as fp:
            valid = {json.loads(line)["chunk_id"] for line in fp if line.strip()}
        print(json.dumps({"valid_chunks": len(valid), "pruned": prune_stale_points(valid)},
                         ensure_ascii=False, indent=2))
        raise SystemExit(0)
    if args.inbox:
        if args.vectors_only or args.limit or args.skip_embed:
            ap.error("--inbox 不能与 --vectors-only / --limit / --skip-embed 同时使用")
        result = ingest_inbox(args.offline)
    elif args.vectors_only:
        if args.limit or args.skip_embed or args.offline:
            ap.error("--vectors-only 需要完整切块及在线嵌入服务")
        with CHUNKS_FILE.open(encoding="utf-8") as fp:
            chunks = [json.loads(line) for line in fp if line.strip()]
        unique_chunks = {chunk["chunk_id"]: chunk for chunk in chunks}
        stats = ingest_stats()
        stats.pop("progress", None)
        result = index_chunks(list(unique_chunks.values()), stats, args.reuse_legacy_vectors)
    else:
        result = ingest(args.limit, args.skip_embed, args.offline)
    print(json.dumps(result, ensure_ascii=False, indent=2))
