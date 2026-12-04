"""内置踝关节扭伤权威语料与药品详情（方案 B）。

来源：默沙东诊疗手册大众版《踝关节扭伤》公开页
https://www.msdmanuals.cn/home/quick-facts-injuries-and-poisoning/sprains-and-other-soft-tissue-injuries/ankle-sprains
药品规格/用法/厂家来自中国医药信息查询平台公开说明书页，真实可追溯。
用法（medqa-rag 目录，容器内）：
    python rag/add_injury_guideline.py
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

SOURCE = "默沙东诊疗手册大众版·踝关节扭伤"
URL = ("https://www.msdmanuals.cn/home/quick-facts-injuries-and-poisoning/"
       "sprains-and-other-soft-tissue-injuries/ankle-sprains")
TITLE = "踝关节扭伤-推荐药物【默沙东诊疗手册】"

DRUG_DETAILS = {
    "布洛芬": {"manufacturer": "中美天津史克制药有限公司", "dosage_form": "0.3g 缓释胶囊",
                "usage": "口服，一次1粒，一日2次，餐后服用",
                "manual_source": "中国医药信息查询平台",
                "url": "https://m.dayi.org.cn/drug/1151907"},
    "对乙酰氨基酚": {"manufacturer": "上海强生制药有限公司", "dosage_form": "0.5g 片剂",
                    "usage": "口服，一次0.5g；若持续疼痛可间隔4-6小时重复，24小时不超过2g",
                    "manual_source": "中国医药信息查询平台",
                    "url": "https://m.dayi.org.cn/drug/1152033"},
    "双氯芬酸二乙胺乳胶剂": {"manufacturer": "北京诺华制药有限公司", "dosage_form": "1% 20g 乳胶剂",
                             "usage": "外用，按疼痛面积大小一次2-4g，一日3-4次",
                             "manual_source": "中国医药信息查询平台",
                             "url": "https://m.dayi.org.cn/drug/1025537"},
    "云南白药气雾剂": {"manufacturer": "云南白药集团股份有限公司", "dosage_form": "50g/85g 气雾剂",
                       "usage": "外用，喷于伤患处，一日3-5次",
                       "manual_source": "中国医药信息查询平台",
                       "url": "https://m.dayi.org.cn/drug/1016933"},
}

CONTENT = (
    "踝关节扭伤急性期采用保护、休息、冰敷、加压、抬高（PRICE）原则：避免患肢负重，"
    "用毛巾包裹冰袋冰敷，每次15-20分钟；用弹性绷带加压包扎并抬高患肢。"
    "疼痛明显时可服用对乙酰氨基酚或非甾体抗炎药，如布洛芬；局部可外用双氯芬酸二乙胺乳胶剂，"
    "中成药可选用云南白药气雾剂。"
    "不建议常规使用糖皮质激素或抗风湿药，这类药物不用于单纯踝关节扭伤。"
    "常用药物：布洛芬、对乙酰氨基酚、双氯芬酸二乙胺乳胶剂、云南白药气雾剂。"
)

DOC = {
    "name": "踝关节扭伤", "dept": "骨科", "section": "推荐药物", "title": TITLE,
    "source": SOURCE, "url": URL, "date": "2024-01-01",
    "desc": "踝关节扭伤急性期以 PRICE 原则为主，疼痛明显时可口服 NSAIDs 或外用止痛药。",
    "symptom": ["踝部疼痛", "肿胀", "瘀斑", "活动受限"],
    "drug": ["布洛芬", "对乙酰氨基酚", "双氯芬酸二乙胺乳胶剂", "云南白药气雾剂"],
    "prevent": ["运动前热身", "佩戴护踝", "避免疲劳状态下运动"],
    "drug_list": ["布洛芬", "对乙酰氨基酚", "双氯芬酸二乙胺乳胶剂", "云南白药气雾剂"],
    "drug_details": DRUG_DETAILS,
    "content": CONTENT,
}


def build_record() -> dict:
    doc_id = hashlib.sha256(f"{DOC['name']}|{DOC['section']}|扭伤指南".encode()).hexdigest()[:32]
    return {**DOC, "doc_id": doc_id, "alias": ""}


def build_chunk(record: dict) -> dict:
    text = f"{record['title']}｜{record['section']}｜{record['content']}"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {
        "chunk_id": digest[:32], "doc_id": record["doc_id"], "text": text,
        "section": record["section"], "title": record["title"], "source": record["source"],
        "url": record["url"], "date": record["date"], "content_hash": digest[:16],
        "entities": ["踝关节扭伤", "扭伤", "踝部扭伤", *record["drug_list"]],
        "is_teaching": False, "kb_scope": "authoritative",
        "review_status": "source_checked", "source_name": record["source"],
        "author": "默沙东诊疗手册", "drug_list": record["drug_list"],
        "drug_details": record["drug_details"],
    }


def main() -> int:
    record = build_record()
    added = append_clean([record])
    raw_added = append_raw([record])
    stats: dict = {}
    index_chunks([build_chunk(record)], stats)
    print(json.dumps({"new_docs": added, "new_raw": raw_added, "stats": stats},
                     ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
