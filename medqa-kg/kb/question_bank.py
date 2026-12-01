"""问句题库：生成 9 类意图的训练问句、标准答案与回归样本。"""
from __future__ import annotations

import json
import random
from collections import defaultdict

from config import DICT_PATH, QUESTION_BANK
from ingest import load_clean_records

INTENTS = {
    "ask_drug": "问药",
    "ask_symptom": "问症状",
    "ask_check": "问检查",
    "ask_prevent": "问预防",
    "ask_complication": "问并发症",
    "ask_plan": "问治疗",
    "ask_cycle": "问周期",
    "ask_interaction": "问相互作用",
    "ask_disease": "症状问病",
}

TEMPLATES = {
    "ask_drug": ["{d}吃什么药", "{d}用什么药治疗", "{d}的常用药物有哪些"],
    "ask_symptom": ["{d}有哪些症状", "{d}的症状表现是什么", "{d}会有什么表现"],
    "ask_check": ["{d}需要做什么检查", "{d}怎么确诊", "{d}的检查项目有哪些"],
    "ask_prevent": ["怎么预防{d}", "{d}如何预防", "{d}的预防措施有哪些"],
    "ask_complication": ["{d}有哪些并发症", "{d}会引发什么并发症", "{d}严重了会怎样"],
    "ask_plan": ["{d}怎么治疗", "{d}的治疗方案是什么", "{d}如何治疗"],
    "ask_cycle": ["{d}治疗周期多久", "{d}需要治疗多长时间", "{d}多久能好"],
    "ask_interaction": ["{a}和{b}能一起吃吗", "{a}与{b}有相互作用吗", "{a}和{b}可以联用吗"],
    "ask_disease": ["{s}可能是什么病", "出现{s}是什么原因", "{s}要警惕哪些疾病"],
}


def aggregate(records: list[dict]) -> list[dict]:
    """按疾病聚合多来源段落，union 六字段。"""
    merged: dict[str, dict] = {}
    for rec in records:
        name = rec.get("name") or ""
        if not name:
            continue
        item = merged.setdefault(name, {
            "name": name, "dept": rec.get("dept", ""), "desc": rec.get("desc", ""),
            "symptom": set(), "drug": set(), "check": set(), "prevent": set(),
            "complication": set(), "plan": "", "cycle": "", "interaction": "",
            "source": rec.get("source", ""), "doc_id": rec.get("doc_id", ""), "url": rec.get("url", ""),
        })
        for field in ("symptom", "drug", "check", "prevent", "complication"):
            item[field].update(rec.get(field) or [])
        for field in ("desc", "plan", "cycle", "interaction"):
            if not item[field] and rec.get(field):
                item[field] = rec[field]
    out = []
    for item in merged.values():
        item = dict(item)
        for field in ("symptom", "drug", "check", "prevent", "complication"):
            item[field] = sorted(item[field])
        out.append(item)
    return sorted(out, key=lambda x: x["name"])


def _answer(intent: str, item: dict, a: str = "", b: str = "") -> str:
    name = item["name"]
    if intent == "ask_drug":
        return f"{name}常用药物：{'、'.join(item['drug'][:5])}。请在医生或药师指导下使用，孕妇慎用。"
    if intent == "ask_symptom":
        return f"{name}常见症状：{'、'.join(item['symptom'][:6])}。"
    if intent == "ask_check":
        return f"{name}常用检查：{'、'.join(item['check'][:5])}。"
    if intent == "ask_prevent":
        return f"预防{name}：{'、'.join(item['prevent'][:5])}。"
    if intent == "ask_complication":
        return f"{name}可能并发症：{'、'.join(item['complication'][:5])}。"
    if intent == "ask_plan":
        return item.get("plan") or f"{name}建议及时就医，在医生指导下规范治疗。"
    if intent == "ask_cycle":
        return item.get("cycle") or "治疗周期因人而异，请遵医嘱并定期复诊。"
    if intent == "ask_interaction":
        return f"{a}与{b}联用可能增加不良反应风险，禁止自行加量，合用前请咨询医生。"
    return f"出现{'、'.join(item['symptom'][:3])}可能与{name}相关，需结合检查由医生判断。"


def generate_questions(records: list[dict]) -> list[dict]:
    random.seed(42)
    items = aggregate(records)
    bank: list[dict] = []
    qid = 0
    for item in items:
        if not item["name"]:
            continue
        for intent in ("ask_drug", "ask_symptom", "ask_check", "ask_prevent", "ask_complication", "ask_plan", "ask_cycle"):
            for tpl in TEMPLATES[intent][:2]:
                qid += 1
                q = tpl.format(d=item["name"])
                bank.append({
                    "qid": f"Q{qid:06d}", "question": q, "intent": intent,
                    "entity": item["name"], "entity_type": "Disease",
                    "answer": _answer(intent, item), "source_doc": item["doc_id"], "url": item["url"],
                })
        for a, b in zip(item["drug"][:2], item["drug"][1:3]):
            for tpl in TEMPLATES["ask_interaction"][:2]:
                qid += 1
                bank.append({
                    "qid": f"Q{qid:06d}", "question": tpl.format(a=a, b=b), "intent": "ask_interaction",
                    "entity": a, "entity_type": "Drug",
                    "answer": _answer("ask_interaction", item, a, b), "source_doc": item["doc_id"], "url": item["url"],
                })
    # 症状问病：用症状实体反查相关疾病
    by_symptom = defaultdict(list)
    for item in items:
        for s in item["symptom"]:
            by_symptom[s].append(item["name"])
    for symptom, diseases in by_symptom.items():
        if len(diseases) < 2:
            continue
        sample = diseases[:3]
        for tpl in TEMPLATES["ask_disease"][:2]:
            qid += 1
            bank.append({
                "qid": f"Q{qid:06d}", "question": tpl.format(s=symptom), "intent": "ask_disease",
                "entity": symptom, "entity_type": "Symptom",
                "answer": f"出现{symptom}可能与{'、'.join(sample)}等相关，需结合检查由医生判断。",
                "source_doc": "", "url": "",
            })
    return bank


def build_and_save(records: list[dict] | None = None) -> list[dict]:
    records = records if records is not None else load_clean_records()
    bank = generate_questions(records)
    QUESTION_BANK.write_text(json.dumps({
        "intents": INTENTS, "total": len(bank), "items": bank,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        from ingest import get_mongo
        db = get_mongo()
        db.question_bank.delete_many({})
        if bank:
            db.question_bank.insert_many([dict(x) for x in bank])
    except Exception:
        pass
    return bank


def load_bank() -> list[dict]:
    if QUESTION_BANK.exists():
        return json.loads(QUESTION_BANK.read_text(encoding="utf-8")).get("items", [])
    return []


def demo_cases() -> list[dict]:
    """四类降级演示用例：正常、澄清、高风险、知识缺失。"""
    bank = load_bank()
    normal = [x for x in bank if x["intent"] == "ask_drug"][:2]
    cases = [{"type": "normal", "question": x["question"], "intent": x["intent"]} for x in normal]
    cases += [
        {"type": "clarify", "question": "这个药怎么吃", "intent": "clarify"},
        {"type": "risk", "question": "孕妇感冒能吃布洛芬吗", "intent": "risk"},
        {"type": "empty", "question": "布洛芬的治疗周期是多久", "intent": "empty"},
    ]
    return cases


def ner_corpus(records: list[dict] | None = None) -> list[dict]:
    """用词典在问句上做最长匹配，自动生成字符级 BIO 标注。"""
    if not DICT_PATH.exists():
        return []
    entity = json.loads(DICT_PATH.read_text(encoding="utf-8"))
    names = sorted(entity.keys(), key=len, reverse=True)
    bank = build_and_save(records) if records else load_bank()
    rows = []
    for item in bank[:3000]:
        text = item["question"]
        tags = ["O"] * len(text)
        i = 0
        while i < len(text):
            hit = None
            for name in names:
                if text.startswith(name, i) and len(name) > 1:
                    hit = name
                    break
            if hit:
                tags[i] = f"B-{entity[hit]['type']}"
                for j in range(i + 1, i + len(hit)):
                    tags[j] = f"I-{entity[hit]['type']}"
                i += len(hit)
            else:
                i += 1
        rows.append({"text": text, "tags": tags, "intent": item["intent"]})
    return rows
