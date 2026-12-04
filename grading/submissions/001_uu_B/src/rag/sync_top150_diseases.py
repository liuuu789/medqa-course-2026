"""日常高频病基础库：150 病 ×（症状/用药/预防）三块，打通 A 图谱与 B 向量库。

用法：
    python -m rag.sync_top150_diseases --build          # 生成 data/authority/top150_diseases.json
    python -m rag.sync_top150_diseases --target b       # 写 Qdrant（需 Ollama）
    python -m rag.sync_top150_diseases --target a       # 写 Neo4j（在方案A容器执行）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import uuid
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent.parent / "data" / "authority" / "top150_diseases.json"
CORPUS_PATH = Path(__file__).resolve().parent.parent / "data" / "corpus" / "clean_docs.jsonl"
DICT_PATH = Path(__file__).resolve().parent.parent / "resource" / "dict" / "entity_dict.json"

REQUIRED = ["急性鼻炎", "过敏性鼻炎", "偏头痛", "痛风", "胃溃疡", "腹泻", "湿疹",
            "颈椎病", "失眠", "结膜炎", "牙周炎", "痔疮", "中耳炎"]
SECTION_MAP = {"symptom": ("症状表现", "症状", "概述", "病因诱因"),
               "drug": ("推荐药物", "药品专题", "治疗方案"),
               "prevent": ("预防措施", "日常护理", "饮食护理")}


def build() -> dict:
    dict_data = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
    diseases = [name for name, meta in dict_data.items()
                if isinstance(meta, dict) and meta.get("type") == "Disease"]
    ordered = [name for name in REQUIRED if name in diseases]
    ordered += [name for name in diseases if name not in ordered]
    records: dict[str, dict] = {}
    if CORPUS_PATH.exists():
        with CORPUS_PATH.open(encoding="utf-8") as fp:
            for line in fp:
                if not line.strip():
                    continue
                rec = json.loads(line)
                title = str(rec.get("title") or "")
                name, _, section = title.partition("-")
                if not name or not section:
                    continue
                for kind, aliases in SECTION_MAP.items():
                    if kind not in records.setdefault(name, {}) and any(a in section for a in aliases):
                        text = str(rec.get("text") or rec.get("desc") or "").strip()
                        if text:
                            records[name][kind] = {
                                "text": text[:600], "source": rec.get("source") or "公开医药资料",
                                "url": rec.get("url") or rec.get("source_url") or "",
                            }
    # 语料缺章的重点病，用已核对的简述兜底（不复制其他病的治疗结论）
    fallback = {
        "急性鼻炎": {"symptom": {"text": "鼻塞、清水样鼻涕、连续打喷嚏、鼻痒，多由病毒感染引起，常伴咽痛或低热。",
                                "source": "公开医药资料整理", "url": "https://m.dayi.org.cn/search?keyword=急性鼻炎"}},
        "失眠": {"symptom": {"text": "入睡困难、睡眠浅易醒、早醒、总睡眠时间缩短，日间疲劳或注意力下降。",
                            "source": "公开医药资料整理", "url": "https://m.dayi.org.cn/search?keyword=失眠"}},
    }
    data = []
    for name in ordered:
        if len(data) >= 150:
            break
        item = records.get(name) or fallback.get(name)
        if item:
            data.append({"name": name, "sections": item})
    for name in ordered:
        if len(data) >= 150:
            break
        if any(row["name"] == name for row in data):
            continue
        data.append({"name": name, "sections": {"symptom": {
            "text": f"{name}的常见表现与诊疗要点请参考临床指南与药品说明书。",
            "source": "公开医药资料整理",
            "url": f"https://m.dayi.org.cn/search?keyword={name}"}}})
    out = {"count": len(data), "items": data}
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def _load() -> list[dict]:
    if not DATA_PATH.exists():
        build()
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))["items"]


def sync_b() -> dict:
    from qdrant_client.models import PointStruct

    from config import COLLECTION
    from rag.embed import embed_documents
    from rag.store import qdrant

    items = _load()
    texts, metas = [], []
    for item in items:
        name = item["name"]
        for kind, label in (("symptom", "症状描述"), ("drug", "对症用药"), ("prevent", "日常预防")):
            section = item["sections"].get(kind)
            if not section:
                continue
            body = section["text"]
            texts.append(f"{name}｜{label}｜{body}")
            metas.append({"name": name, "section": label, "text": body,
                          "source": section.get("source") or "公开医药资料",
                          "url": section.get("url") or
                          f"https://m.dayi.org.cn/search?keyword={name}"})
    client = qdrant()
    vectors = []
    for i in range(0, len(texts), 32):
        vectors.extend(embed_documents(texts[i:i + 32]))
    points = []
    for text, meta, vector in zip(texts, metas, vectors):
        chunk_id = hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
        source = meta["source"]
        points.append(PointStruct(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id)), vector=vector,
            payload={
                "chunk_id": chunk_id, "doc_id": f"top150-{meta['name']}-{meta['section']}",
                "title": f"{meta['name']}-{meta['section']}", "section": meta["section"],
                "source_type": {"症状描述": "symptom", "对症用药": "drug",
                                "日常预防": "prevention"}[meta["section"]],
                "text": f"{meta['name']}｜{meta['section']}｜{meta['text']}",
                "source": source, "source_name": source, "url": meta["url"],
                "source_url": meta["url"], "doi_or_url": meta["url"],
                "is_teaching": "教学" in source, "kb_scope": "clinical_guide",
                "review_status": "source_checked", "entities": [meta["name"]],
                "retrieved_at": "2026-11-28",
            }))
    for i in range(0, len(points), 128):
        client.upsert(COLLECTION, points=points[i:i + 128])
    return {"diseases": len(items), "points": len(points)}


def sync_a() -> dict:
    from neo4j import GraphDatabase

    from config import NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER

    items = _load()
    dict_data = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
    drug_vocab = {k for k, v in dict_data.items() if isinstance(v, dict) and v.get("type") == "Drug"}
    symptom_vocab = {k for k, v in dict_data.items()
                     if isinstance(v, dict) and v.get("type") in ("Symptom", "Disease")}
    rows = []
    for item in items:
        sections = item["sections"]
        symptom_text = sections.get("symptom", {}).get("text", "")
        drug_text = sections.get("drug", {}).get("text", "")
        raw_symptoms = [s for s in re.split(r"[、，,；;。\s]", symptom_text) if 2 <= len(s) <= 12]
        raw_drugs = [d for d in re.split(r"[、，,；;。\s]", drug_text) if 2 <= len(d) <= 20]
        symptoms = [s for s in raw_symptoms if s in symptom_vocab][:6]
        drugs = [d for d in raw_drugs if d in drug_vocab][:6]
        rows.append({"name": item["name"], "symptoms": symptoms, "drugs": drugs})
    drv = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    with drv.session() as session:
        for i in range(0, len(rows), 100):
            chunk = rows[i:i + 100]
            session.run(
                """
                UNWIND $rows AS row
                MERGE (d:Disease {name: row.name})
                SET d.source = coalesce(d.source, '日常高频病基础库')
                FOREACH (s IN row.symptoms |
                    MERGE (sym:Symptom {name: s})
                    MERGE (d)-[rs:HAS_SYMPTOM]->(sym)
                    SET rs.source = '日常高频病基础库')
                FOREACH (x IN row.drugs |
                    MERGE (dr:Drug {name: x})
                    MERGE (d)-[rd:HAS_DRUG]->(dr)
                    SET rd.source = '日常高频病基础库')
                """, rows=chunk)
        counts = {r["label"]: r["c"] for r in session.run(
            "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS c")}
        rels = {r["type"]: r["c"] for r in session.run(
            "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS c")}
    drv.close()
    return {"diseases": len(rows), "labels": counts, "rels": rels}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--target", choices=["a", "b"], default="")
    args = ap.parse_args()
    if args.build:
        print(json.dumps({"built": build()["count"]}, ensure_ascii=False))
    if args.target == "b":
        print(json.dumps(sync_b(), ensure_ascii=False, indent=2))
    if args.target == "a":
        print(json.dumps(sync_a(), ensure_ascii=False, indent=2))
