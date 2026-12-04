"""定向导入：把已核对的 5 种药品权威明细清洗后直接 upsert 进 Qdrant。

数据源为 rag/drug_fallback.py 的内置兜底字典（防反爬导致演示失败）。
payload 每条记录独立绑定 drug_name / manufacturer / inventor / launch_date /
authoritative_source / source_url，供生成约束与前端证据卡读取。

用法（medqa-rag 目录）：
    python rag/ingest_drug_details.py
容器内运行需带 PYTHONPATH=/app：
    docker compose -p medqa_b exec -T -e PYTHONPATH=/app api python rag/ingest_drug_details.py
"""
from __future__ import annotations

import hashlib
import json
import uuid

from clean import clean_text
from config import COLLECTION, INBOX_DIR
from rag.drug_fallback import DRUGS, DRUG_USAGE, MIGRAINE_EVIDENCE_SOURCES
from rag.embed import embed_documents
from rag.ingest import (DRUG_FIELD_LABELS, DRUG_PROFILE_FIELDS, MISSING,
                        extract_drug_fields, payload_metadata)
from rag.store import qdrant
from qdrant_client.http import models as qm

EVIDENCE_SECTION = "药品证据"


def build_payload(drug: dict, existing_chunk_id: str = "") -> dict:
    """组装与 inbox 药品档案同构的 payload；复用旧 chunk_id 原地更新，避免重复卡。"""
    usage = DRUG_USAGE.get(drug["drug_name"], {})
    usage_text = usage.get("usage", "未收录")
    precaution_text = usage.get("precautions", "未收录")
    profile = "；".join(f"{DRUG_FIELD_LABELS[key]}：{drug[key]}" for key in DRUG_PROFILE_FIELDS)
    text = clean_text(f"{drug['display_name']}｜药品档案｜{profile}；"
                      f"用法用量：{usage_text}；注意事项：{precaution_text}")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    chunk_id = existing_chunk_id or digest[:32]
    metadata = payload_metadata(source=drug["authoritative_source"], author=drug["inventor"],
                                published=drug["approval_date"], url=drug["evidence_url"],
                                section="药品档案", text=text)
    return {
        "chunk_id": chunk_id, "doc_id": f"drug-detail-{drug['slug']}",
        "title": drug["display_name"], "section": "药品档案",
        "source": drug["authoritative_source"], "url": drug["evidence_url"],
        "source_name": drug["authoritative_source"],
        "date": drug["approval_date"], "entities": [drug["drug_name"]],
        "source_url": drug["evidence_url"], "source_urls": drug["source_urls"],
        "usage": usage_text, "precautions": precaution_text,
        "content_hash": digest[:16], **metadata, **drug, "text": text,
    }


def existing_chunk_id(client, drug_name: str) -> str:
    """按通用名 + 药品档案定位旧点，原地更新 chunk_id。"""
    points, _ = client.scroll(
        COLLECTION,
        scroll_filter=qm.Filter(must=[
            qm.FieldCondition(key="drug_name", match=qm.MatchValue(value=drug_name)),
            qm.FieldCondition(key="section", match=qm.MatchValue(value="药品档案")),
        ]),
        limit=5, with_payload=True)
    return (points[0].payload or {}).get("chunk_id", "") if points else ""


def build_evidence_payload(source: dict) -> dict:
    """单条权威证据来源 → 独立切块（section=药品证据），药名/厂商/适应症/来源名称/URL 全进 payload。"""
    text = clean_text(
        f"{source['display_name']}｜{EVIDENCE_SECTION}｜药名：{source['drug_name']}；"
        f"生产厂商：{source['manufacturer']}；适应症：{source['indications']}；"
        f"来源名称：{source['authoritative_source']}；证据等级：{source['evidence_level']}；"
        f"核心结论：{source['summary']}")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    metadata = payload_metadata(source=source["authoritative_source"], author=source["inventor"],
                                published=source["approval_date"], url=source["evidence_url"],
                                section=EVIDENCE_SECTION, text=text)
    return {
        "chunk_id": digest[:32], "doc_id": f"drug-evidence-{source['slug']}",
        "title": source["display_name"], "section": EVIDENCE_SECTION,
        "source": source["authoritative_source"], "url": source["evidence_url"],
        "source_name": source["authoritative_source"],
        "date": "", "entities": [source["drug_name"]],
        "source_url": source["evidence_url"], "source_urls": source["source_urls"],
        "launch_date": source.get("launch_date") or "未收录",
        "content_hash": digest[:16], "evidence_level": source["evidence_level"],
        **metadata, **source, "text": text,
    }


def load_profile(drug: dict) -> dict:
    """优先读取 data/inbox/<slug>.drug.md 的 Markdown 字段，缺失时回落内置兜底字典。"""
    path = INBOX_DIR / f"{drug['slug']}.drug.md"
    if not path.exists():
        return drug
    fields = extract_drug_fields(path.read_text(encoding="utf-8"))
    merged = dict(drug)
    for key in DRUG_PROFILE_FIELDS:
        value = fields.get(key)
        if not value or value == MISSING:
            continue
        current = str(drug.get(key) or "")
        # 正则会被“，/。”截断（如上市时间只剩年份、发明人被截半），此时保留兜底完整值
        if current and value != current and value in current:
            continue
        merged[key] = value
    return merged


def main() -> int:
    client = qdrant()
    payloads = [build_payload(load_profile(drug), existing_chunk_id(client, drug["drug_name"]))
                for drug in DRUGS]
    payloads += [build_evidence_payload(source) for source in MIGRAINE_EVIDENCE_SOURCES]
    vectors = embed_documents([payload["text"] for payload in payloads])
    points = [qm.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, payload["chunk_id"])),
                             vector=vector, payload=payload)
              for payload, vector in zip(payloads, vectors)]
    client.upsert(COLLECTION, points=points, wait=True)

    summary = {
        "collection": COLLECTION, "drugs": len(DRUGS), "evidence_sources": len(MIGRAINE_EVIDENCE_SOURCES),
        "items": [{"drug_name": payload.get("drug_name"), "display_name": payload.get("display_name"),
                   "manufacturer": payload.get("manufacturer"), "inventor": payload.get("inventor"),
                   "launch_date": payload.get("launch_date") or payload.get("approval_date"),
                   "section": payload.get("section"), "source_url": payload.get("source_url")}
                  for payload in payloads],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
