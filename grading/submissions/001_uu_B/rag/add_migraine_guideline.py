"""内置偏头痛权威指南与说明书语料（方案 B）。

来源均为公开可追溯页面：
- 《中国偏头痛诊治指南（2022版）》梅斯医学指南页
- 《中国偏头痛急性期治疗指南（第一版）》公开 PDF
- 中国医药信息查询平台布洛芬说明书页

按 doc_id 幂等写入 clean/raw 与 Qdrant，供“偏头痛吃什么药”混合召回指南与说明书。
用法（medqa-rag 目录，容器内）：
    python rag/add_migraine_guideline.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from ingest import index_chunks  # noqa: E402
from rag.add_common_diseases import append_clean, append_raw  # noqa: E402

DATE = "2022-12-15"
GUIDE = "中国偏头痛诊治指南（2022版）"
GUIDE_URL = "https://www.medsci.cn/guideline/show_article.do?id=e50bd1c002892a6a"
ACUTE = "中国偏头痛急性期治疗指南（第一版）"
ACUTE_URL = "https://www.ddzxhospital.com/library/up_f/file/20250208/202502081046372325.pdf"
MANUAL = "中国医药信息查询平台（药品说明书）"
MANUAL_URL = "https://m.dayi.org.cn/drug/1156134"

DOCS = [
    {
        "name": "偏头痛", "dept": "神经内科", "section": "概述", "title": f"偏头痛-概述【{GUIDE}】",
        "source": GUIDE, "url": GUIDE_URL, "date": DATE,
        "desc": "偏头痛是位列第二的常见神经系统失能性疾病，我国18～65岁人群年患病率为9.3%。",
        "symptom": ["反复发作性头痛", "单侧搏动性头痛", "恶心", "呕吐", "畏光", "畏声"],
        "drug": ["布洛芬", "对乙酰氨基酚", "舒马普坦", "利扎曲普坦", "佐米曲普坦", "托吡酯", "美托洛尔"],
        "prevent": ["规律作息", "避免诱因", "记录头痛日记", "遵医嘱预防性用药"],
        "content": "偏头痛是位列第二的常见神经系统失能性疾病，我国18～65岁人群年患病率为9.3%，"
                   "女性多见。临床特征为反复发作、多为单侧的中重度搏动性头痛，常同时伴恶心、呕吐、畏光和畏声。"
                   "我国病人就诊率仅52.9%，医师正确诊断率仅13.8%，普遍存在预防性治疗不足与镇痛药物过度使用。",
    },
    {
        "name": "偏头痛", "dept": "神经内科", "section": "急性发作期用药", "title": f"偏头痛-急性发作期用药【{GUIDE}】",
        "source": GUIDE, "url": GUIDE_URL, "date": DATE,
        "desc": "急性期治疗首选非甾体抗炎药或对乙酰氨基酚，中重度或疗效不佳者可选曲普坦类。",
        "symptom": ["搏动性头痛", "恶心", "畏光", "畏声"],
        "drug": ["布洛芬", "对乙酰氨基酚", "舒马普坦", "利扎曲普坦", "佐米曲普坦"],
        "prevent": ["避免每月使用急性期药物超过10天"],
        "content": "急性期治疗原则上建议使用非甾体抗炎药（NSAIDs）或对乙酰氨基酚治疗轻-中度发作；"
                   "对于中重度发作或对非甾体抗炎药治疗效果不佳者，可选用含咖啡因的复方制剂"
                   "（如阿司匹林+对乙酰氨基酚+咖啡因）或偏头痛特异性药物（如曲普坦类）。"
                   "无论选择何种急性期治疗，都应在头痛出现后尽早使用；NSAIDs、对乙酰氨基酚平均每周不超过2～3天，"
                   "每月不超过10天；曲普坦类平均每周不超过2天，每月不超过8天。",
    },
    {
        "name": "偏头痛", "dept": "神经内科", "section": "急性发作期用药", "title": f"偏头痛-急性发作期药物剂量【{ACUTE}】",
        "source": ACUTE, "url": ACUTE_URL, "date": "2025-02-08",
        "desc": "成人偏头痛急性期口服药物单次推荐剂量与每日最大剂量。",
        "symptom": ["搏动性头痛", "恶心", "呕吐"],
        "drug": ["阿司匹林", "布洛芬", "萘普生", "双氯芬酸", "对乙酰氨基酚", "舒马普坦", "利扎曲普坦", "佐米曲普坦"],
        "prevent": ["避免药物过度使用"],
        "content": "成人偏头痛急性期口服药物推荐剂量：阿司匹林单次300～1000 mg，每日最大4000 mg；"
                   "布洛芬单次400 mg，每日最大800 mg；萘普生单次500～550 mg，每日最大1250 mg；"
                   "双氯芬酸单次50～100 mg，每日最大150 mg；对乙酰氨基酚单次1000 mg，每日最大2000 mg。"
                   "曲普坦类：舒马普坦100 mg，利扎曲普坦10 mg起始，佐米曲普坦2.5～5 mg。"
                   "NSAIDs缓释剂型不适用于偏头痛急性发作的治疗。",
    },
    {
        "name": "偏头痛", "dept": "神经内科", "section": "预防性用药", "title": f"偏头痛-预防性用药【{GUIDE}】",
        "source": GUIDE, "url": GUIDE_URL, "date": DATE,
        "desc": "预防性治疗用于降低发作频率与失能程度，常用托吡酯、美托洛尔、氟桂利嗪、阿米替林等。",
        "symptom": ["频繁发作", "发作持续时间长", "急性期治疗无效"],
        "drug": ["托吡酯", "美托洛尔", "氟桂利嗪", "阿米替林", "丙戊酸钠"],
        "prevent": ["小剂量单药起始", "缓慢加量", "规律随访"],
        "drug_list": ["托吡酯", "美托洛尔", "氟桂利嗪", "阿米替林", "丙戊酸钠"],
        "drug_aliases": {"托吡酯": "topiramate", "美托洛尔": "metoprolol",
                         "氟桂利嗪": "flunarizine", "阿米替林": "amitriptyline",
                         "丙戊酸钠": "valproic acid"},
        "usage": "从小剂量单药起始，缓慢加量，具体剂量遵医嘱（托吡酯 50～200 mg/d、美托洛尔 50～200 mg/d）",
        "content": "预防性治疗的目的是降低发作频率、减轻发作程度、减少失能、增加急性期治疗疗效。"
                   "常用药物：托吡酯50～200 mg/d，对发作性及慢性偏头痛有效；美托洛尔50～200 mg/d；"
                   "氟桂利嗪对偏头痛预防性治疗证据充足；阿米替林尤其适用于合并紧张型头痛或抑郁状态者；"
                   "丙戊酸钠对偏头痛预防有效，长期使用需监测血常规、肝功能。预防用药应从小剂量单药开始，缓慢加量。",
    },
    {
        "name": "偏头痛", "dept": "神经内科", "section": "药品说明书", "title": "布洛芬缓释胶囊-药品说明书",
        "source": MANUAL, "url": MANUAL_URL, "date": "2024-01-01",
        "desc": "布洛芬缓释胶囊（芬必得）说明书要点，用于缓解偏头痛等轻至中度疼痛。",
        "symptom": ["头痛", "偏头痛", "牙痛", "肌肉痛"],
        "drug": ["布洛芬"],
        "prevent": ["对本品过敏者禁用", "活动性消化道溃疡者禁用"],
        "drug_name": "布洛芬", "generic_name": "布洛芬", "manufacturer": "中美天津史克制药有限公司",
        "dosage_form": "0.3g 缓释胶囊", "usage": "口服，一次1粒，一日2次，餐后服用",
        "content": "通用名：布洛芬。商品名：芬必得。生产厂家：中美天津史克制药有限公司。"
                   "规格/剂型：0.3g 缓释胶囊。用法用量：口服，一次1粒，一日2次，餐后服用。"
                   "适应症：用于缓解轻至中度疼痛，如偏头痛、头痛、牙痛、肌肉痛。"
                   "注意事项：对本品过敏者禁用，活动性消化道溃疡者禁用。",
    },
]


def build_records() -> list[dict]:
    records = []
    for doc in DOCS:
        doc_id = hashlib.sha256(f"{doc['name']}|{doc['section']}|偏头痛指南".encode()).hexdigest()[:32]
        records.append({**doc, "doc_id": doc_id, "alias": ""})
    return records


def build_chunks(records: list[dict]) -> list[dict]:
    chunks = []
    for record in records:
        text = f"{record['title']}｜{record['section']}｜{record['content']}"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        chunks.append({
            "chunk_id": digest[:32], "doc_id": record["doc_id"], "text": text,
            "section": record["section"], "title": record["title"], "source": record["source"],
            "url": record["url"], "date": record["date"], "content_hash": digest[:16],
            "entities": ["偏头痛", *record["drug"]],
            "is_teaching": False, "kb_scope": "authoritative",
            "review_status": "source_checked", "source_name": record["source"],
            "author": "中国医师协会神经内科医师分会 / 中国研究型医院学会头痛与感觉障碍专业委员会",
            "drug_name": record.get("drug_name", ""), "generic_name": record.get("generic_name", ""),
            "manufacturer": record.get("manufacturer", ""), "usage": record.get("usage", ""),
            "dosage_form": record.get("dosage_form", ""),
            "drug_list": record.get("drug_list", []),
            "drug_aliases": record.get("drug_aliases", {}),
        })
    return chunks


def main() -> int:
    records = build_records()
    added = append_clean(records)
    raw_added = append_raw(records)
    stats: dict = {}
    chunks = build_chunks(records)
    index_chunks(chunks, stats)
    print(json.dumps({"records": len(records), "new_docs": added, "new_raw": raw_added,
                      "chunks": len(chunks), "stats": stats}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
