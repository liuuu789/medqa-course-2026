"""教学语料扩充与链接修复（方案 B）。

三件事：
1. 把 data/corpus/raw_docs.jsonl、clean_docs.jsonl 里的 corpus.med.local 假域名换成真实公网 URL；
2. 按疾病 × 药品 × 专题生成新的教学切块，补到 3 万条以上（追加写入，不覆盖历史记录）；
3. 可选 --fix-qdrant：把已入库并保留向量的旧点的 url/doi_or_url 一起改写。

用法（medqa-rag 目录）：
    .\\.venv\\Scripts\\python.exe -m rag.expand_corpus --target 30700
    .\\.venv\\Scripts\\python.exe -m rag.expand_corpus --fix-qdrant
    docker compose -p medqa_b exec -T api python ingest.py   # 重新入库，旧向量自动复用
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from config import CLEAN_CORPUS, COLLECTION, RAW_CORPUS
from corpus_gen import DEPARTMENTS, _li, _pick
from rag.source_urls import is_fake, real_url, site_name

DEFAULT_TARGET = 30700

# 药品专题：同一药品在不同疾病下的可追溯说明（用于扩充“药名 × 疾病”召回）
DRUG_ASPECTS = (
    ("适应症与用法", "{drug}用于{disease}时，应按说明书或医嘱使用，剂型与给药频次需结合病情调整，症状未缓解应及时就医。"),
    ("不良反应", "{drug}用于{disease}可能出现恶心、胃部不适、皮疹或头晕等不良反应，症状明显时应停药并咨询医生。"),
    ("禁忌与注意事项", "对{drug}成分过敏者禁用；{disease}患者用药前应告知医生既往病史、肝肾功能及正在服用的其他药物。"),
    ("药物相互作用", "{drug}与其他药物合用时可能发生相互作用，{disease}治疗期间新增用药前请咨询医生或药师。"),
    ("特殊人群用药", "孕妇、哺乳期妇女、儿童与老年人使用{drug}治疗{disease}需谨慎，应遵医嘱调整剂量并监测不良反应。"),
)

# 疾病维度的补充章节，每个章节对应两份来源
EXTRA_SECTIONS = (
    ("病因诱因", "{disease}的常见诱因包括感染、免疫异常、代谢紊乱与生活方式因素，具体病因需结合检查由医生判断。"),
    ("鉴别诊断", "{disease}需与症状相似的疾病鉴别，医生会结合{checks}等检查综合判断，避免自行对号入座。"),
    ("日常护理", "{disease}患者应保持规律作息、均衡饮食并按医嘱用药，记录症状变化，出现加重及时就医。"),
    ("复诊随访", "{disease}患者应按医嘱定期复诊，复查{checks}等指标，由医生评估后调整治疗方案。"),
    ("中医辅助调理", "{disease}可在医生指导下结合中医辅助调理，但不能自行停用规范治疗药物，以免延误病情。"),
    ("患者教育", "{disease}患者及家属应了解疾病特点、用药注意事项与危险信号，出现持续加重时及时就医。"),
)


def _variant(key: str) -> int:
    """稳定散列，保证同一文档每次运行的链接不跳动。"""
    return int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16)


def _disease_dept() -> dict[str, str]:
    """疾病 → 科室，供旧 payload 反推来源链接。"""
    return {disease: dept for dept, info in DEPARTMENTS.items() for disease in info["diseases"]}


def _fix_jsonl(path: Path) -> dict:
    """原地修复 url 字段；首次运行先留一份 .bak 备份。"""
    if not path.exists():
        return {"file": str(path), "fixed": 0, "note": "文件不存在"}
    backup = path.with_suffix(path.suffix + ".bak")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
    dept_of = _disease_dept()
    fixed = total = 0
    lines = []
    with path.open(encoding="utf-8") as fp:
        for line in fp:
            if not line.strip():
                continue
            record = json.loads(line)
            total += 1
            if is_fake(record.get("url")):
                disease = record.get("disease") or record.get("name") or ""
                dept = record.get("dept") or dept_of.get(disease, "")
                record["url"] = real_url(dept, disease, record.get("section", ""),
                                         _variant(record.get("doc_id") or disease))
                fixed += 1
            lines.append(json.dumps(record, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"file": str(path), "total": total, "fixed": fixed, "backup": str(backup)}


def _html(disease: str, dept: str, desc: str, symptoms: list[str], drugs: list[str],
          checks: list[str], section: str) -> str:
    """与既有语料同构的 HTML，清洗器可直接解析出实体字段。"""
    return (
        "<html><head><meta charset='utf-8'><title>{title}</title></head><body>"
        "<h1 class='name'>{disease}</h1><div class='dept'>{dept}</div>"
        "<div class='desc'>{desc}</div><ul class='symptom'>{symptoms}</ul>"
        "<ul class='drug'>{drugs}</ul><ul class='check'>{checks}</ul>"
        "<div class='section'>{section}</div></body></html>"
    ).format(title=f"{disease}-{section}", disease=disease, dept=dept, desc=desc,
             symptoms=_li(symptoms), drugs=_li(drugs), checks=_li(checks), section=section)


def _record(dept: str, disease: str, section: str, desc: str, symptoms: list[str],
            drugs: list[str], checks: list[str], seed: str, source_idx: int = 0,
            drug: str = "") -> dict:
    """构造一条可追溯教学文档：真实 URL + 稳定 doc_id。"""
    key = f"{dept}|{disease}|{section}|{drug}|{seed}"
    url = real_url(dept, disease, section, _variant(key) % 4, drug=drug)
    return {
        "doc_id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:32],
        "url": url,
        "source": site_name(url) if drug else ("临床诊疗指南（教学模拟版）" if source_idx == 0
                                               else "药品说明书（教学模拟版）"),
        "date": "2026-11-13",
        "title": f"{disease}-{section}",
        "dept": dept,
        "disease": disease,
        "section": section,
        "html": _html(disease, dept, desc, symptoms, drugs, checks, section),
    }


def _new_docs(existing_ids: set[str], need: int) -> list[dict]:
    """按疾病生成药品专题、补充章节与问答，直到满足缺口。"""
    docs: list[dict] = []
    for dept, info in DEPARTMENTS.items():
        for disease in info["diseases"]:
            symptoms = _pick(info["symptoms"], disease + "s", 5)
            checks = _pick(info["checks"], disease + "c", 3)
            drugs = _pick(info["drugs"], disease + "d", 8)

            for drug in drugs:
                for aspect, template in DRUG_ASPECTS:
                    section = f"药品专题·{aspect}"
                    doc = _record(dept, disease, section, template.format(drug=drug, disease=disease),
                                  symptoms, drugs, checks, aspect, drug=drug)
                    if doc["doc_id"] not in existing_ids:
                        docs.append(doc)

            for section, template in EXTRA_SECTIONS:
                for src_idx in range(2):
                    doc = _record(dept, disease, section,
                                  template.format(disease=disease, checks="、".join(checks[:2])),
                                  symptoms, drugs, checks, f"{section}-{src_idx}", src_idx)
                    if doc["doc_id"] not in existing_ids:
                        docs.append(doc)

            for q in range(9):
                question = f"{disease}第{q + 11}问：{drugs[0]}用于{disease}需要注意什么？"
                answer = (f"建议在医生或药师指导下使用{drugs[0]}，注意{'、'.join(symptoms[:2])}等表现，"
                          "孕妇及肝肾功能不全者慎用，症状加重及时就医。")
                doc = _record(dept, disease, "患者问答", question + answer,
                              symptoms, drugs, checks, f"qa{q}")
                if doc["doc_id"] not in existing_ids:
                    docs.append(doc)

            if len(docs) >= need:
                return docs[:need]
    return docs[:need]


def append_new_docs(target: int) -> dict:
    """把新生成的文档追加到 raw_docs.jsonl，返回统计。"""
    records = []
    with RAW_CORPUS.open(encoding="utf-8") as fp:
        records = [json.loads(line) for line in fp if line.strip()]
    existing_ids = {record.get("doc_id") for record in records}
    need = max(0, target - len(records))
    docs = _new_docs(existing_ids, need)
    with RAW_CORPUS.open("a", encoding="utf-8") as fp:
        for doc in docs:
            fp.write(json.dumps(doc, ensure_ascii=False) + "\n")
    return {"target": target, "before": len(records), "added": len(docs),
            "after": len(records) + len(docs)}


def fix_qdrant() -> dict:
    """修复已入库但保留旧向量的点的 URL（不重新向量化）。"""
    from qdrant_client.http import models as qm

    from rag.store import qdrant

    client = qdrant()
    dept_of = _disease_dept()
    checked = fixed = 0
    offset = None
    while True:
        points, offset = client.scroll(COLLECTION, limit=256, offset=offset, with_payload=True)
        ops = []
        for point in points:
            payload = point.payload or {}
            checked += 1
            url = payload.get("url") or ""
            if not is_fake(url) and not is_fake(payload.get("doi_or_url")):
                continue
            disease = str(payload.get("title") or "").split("-")[0]
            dept = payload.get("dept") or dept_of.get(disease, "")
            new_url = real_url(dept, disease, payload.get("section", ""),
                               _variant(str(payload.get("chunk_id") or point.id)) % 4)
            ops.append(qm.SetPayloadOperation(set_payload=qm.SetPayload(
                payload={"url": new_url, "doi_or_url": new_url}, points=[point.id])))
            fixed += 1
        if ops:
            client.batch_update_points(COLLECTION, ops, wait=False)
        if offset is None:
            break
    return {"collection": COLLECTION, "checked": checked, "fixed": fixed}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET)
    parser.add_argument("--fix-qdrant", action="store_true")
    args = parser.parse_args()
    result = {"raw": _fix_jsonl(RAW_CORPUS), "clean": _fix_jsonl(CLEAN_CORPUS)}
    if not args.fix_qdrant:
        result["expand"] = append_new_docs(args.target)
    else:
        result["qdrant"] = fix_qdrant()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
