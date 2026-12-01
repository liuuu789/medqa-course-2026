"""三元组抽取与数据资产生成（实体词典 / 实体表 / 关系候选表）。"""
from __future__ import annotations

import json
from pathlib import Path

import schema
from config import ASSETS_DIR, TRIPLES_FILE

TYPE_OF_LABEL = {"Disease": "疾病", "Drug": "药品", "Symptom": "症状", "Check": "检查", "Prevent": "预防"}
LIST_RELATIONS = ["HAS_SYMPTOM", "HAS_DRUG", "NEED_CHECK", "PREVENTS", "HAS_COMPLICATION"]
# 教学语料里混入的提示句被误当药名（如“应在医生或药师指导下使用”），入图前剔除
JUNK_DRUG_HINTS = ("应在", "请", "遵医嘱", "需在", "建议", "及时", "立即", "必要时",
                   "注意", "避免", "根据", "如有", "若", "忌", "禁用")


def extract_triples(record: dict) -> list[dict]:
    """clean record -> 三元组列表，方向统一 Disease -> 目标实体。"""
    disease = (record.get("name") or "").strip()
    if not disease:
        return []
    triples: list[dict] = []
    for rel in LIST_RELATIONS:
        field = schema.RELATIONS[rel]["field"]
        target_label = schema.RELATIONS[rel]["target"]
        for value in record.get(field) or []:
            value = (value or "").strip()
            if not value or value == disease:
                continue
            if rel == "HAS_DRUG" and any(hint in value for hint in JUNK_DRUG_HINTS):
                continue
            triples.append({
                "source": disease, "source_label": "Disease",
                "relation": rel, "target": value, "target_label": target_label,
                "source_url": record.get("url", ""), "source_doc": record.get("doc_id", ""),
            })
    # 药品相互作用：从 interaction 文本里找同一记录中的两种药
    drugs = [d for d in (record.get("drug") or []) if d and not any(h in d for h in JUNK_DRUG_HINTS)]
    interaction = record.get("interaction") or ""
    for i, a in enumerate(drugs):
        for b in drugs[i + 1:]:
            if a in interaction and b in interaction:
                triples.append({
                    "source": a, "source_label": "Drug",
                    "relation": "INTERACTS_WITH", "target": b, "target_label": "Drug",
                    "desc": interaction, "source_url": record.get("url", ""), "source_doc": record.get("doc_id", ""),
                })
    return triples


def build_entity_dict(records: list[dict]) -> dict:
    """构造实体词典：name -> {type, cn, dept, id}。"""
    out: dict[str, dict] = {}
    for rec in records:
        disease = (rec.get("name") or "").strip()
        if disease:
            out.setdefault(disease, {"type": "Disease", "cn": "疾病", "dept": rec.get("dept", "")})
        for rel, meta in schema.RELATIONS.items():
            if meta["target"] not in ("Drug", "Symptom", "Check", "Prevent"):
                continue
            field = meta["field"]
            for value in rec.get(field) or []:
                value = (value or "").strip()
                if value:
                    out.setdefault(value, {"type": meta["target"], "cn": TYPE_OF_LABEL[meta["target"]], "dept": rec.get("dept", "")})
    for idx, (name, info) in enumerate(sorted(out.items())):
        info["id"] = f"E{idx:06d}"
    return dict(sorted(out.items(), key=lambda kv: (-len(kv[0]), kv[0])))


def write_assets(records: list[dict], triples: list[dict]) -> dict:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    entity_dict = build_entity_dict(records)
    (ASSETS_DIR / "entity_dict.json").write_text(
        json.dumps(entity_dict, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    entity_table = [
        {"id": info["id"], "name": name, "type": info["type"], "cn": info["cn"]}
        for name, info in entity_dict.items()
    ]
    (ASSETS_DIR / "entity_table.json").write_text(
        json.dumps(entity_table, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (ASSETS_DIR / "relation_candidates.jsonl").open("w", encoding="utf-8") as f:
        for t in triples:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    with TRIPLES_FILE.open("w", encoding="utf-8") as f:
        for t in triples:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    return {
        "entities": len(entity_dict),
        "entity_types": {k: sum(1 for v in entity_dict.values() if v["type"] == k) for k in TYPE_OF_LABEL},
        "triples": len(triples),
    }
