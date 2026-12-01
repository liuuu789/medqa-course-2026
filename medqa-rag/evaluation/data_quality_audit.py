# -*- coding: utf-8 -*-
"""数据质量审计与清洗（两方案通用，对齐闭环流程的「数据清洗」环节）。

审计项：
  1. doc_id 重复行（JSONL 追加修正导致的历史重复）
  2. 同文本重复块
  3. 药理矛盾：NSAID 出现在妊娠/先兆流产/产后/哺乳病种的用药字段
  4. 药理矛盾：降压药出现在非心血管病种的推荐药物/治疗方案字段
  5. 假 URL 残留（corpus.med.local）
  6. 症状串味：骨折模板串味（跛行/晨僵出现在非关节病）
  7. 必填字段为空（name/section/desc）

清洗原则：硬约束要求清洗数据永久保留，因此「不删行」，按 doc_id 追加修正记录
（JSONL 追加 + Mongo upsert），并输出修正统计。

用法（medqa-rag / medqa-kg 目录均可，自动探测）：
    python evaluation/data_quality_audit.py [--side a|b] [--fix]
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT_BY_SIDE = {
    "a": Path(__file__).resolve().parent.parent.parent / "medqa-kg",
    "b": Path(__file__).resolve().parent.parent,  # medqa-rag
}
ROOT = None  # main() 里按 --side 设置
NSAIDS = {"布洛芬", "阿司匹林", "双氯芬酸", "双氯芬酸钠", "吲哚美辛", "萘普生", "芬必得", "拜阿司匹灵"}
PREGNANCY_MARKS = ("妊娠", "先兆流产", "产后", "哺乳")
# 降压/降糖/抗凝类药出现在无关病种的治疗字段视为矛盾（药品→允许病种关键词）
DRUG_SCOPE = {
    "缬沙坦": ("高血压", "心力衰竭", "心衰"),
    "氨氯地平": ("高血压", "心绞痛"),
    "美托洛尔": ("高血压", "心绞痛", "心律失常", "心力衰竭", "心衰"),
    "硝苯地平": ("高血压", "心绞痛"),
    "二甲双胍": ("糖尿病",),
    "阿卡波糖": ("糖尿病",),
    "胰岛素": ("糖尿病",),
    "华法林": ("血栓", "栓塞", "房颤", "心房颤动"),
}
REQUIRED_FIELDS = ("name", "section", "desc")


def iter_clean(path: Path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def audit(records: list[dict]) -> dict:
    problems = {"dup_docid_rows": 0, "dup_text": [], "nsaid_pregnancy": [],
                "drug_scope_mismatch": [], "fake_url": [], "smell_broken": [], "missing_fields": []}
    docid_rows = Counter(r.get("doc_id", "") for r in records)
    problems["dup_docid_rows"] = sum(c - 1 for c in docid_rows.values() if c > 1)
    text_seen, dup_text_counter = Counter(), Counter()
    for r in records:
        name, section = r.get("name", ""), r.get("section", "")
        body = "；".join(str(v) for v in (r.get("drug") or []))
        text_seen[f"{name}|{section}|{body[:120]}"] += 1
        # NSAID × 妊娠
        if any(m in name for m in PREGNANCY_MARKS):
            hit = [d for d in NSAIDS if d in body]
            if hit:
                problems["nsaid_pregnancy"].append(f"{name} ← {'、'.join(hit)}")
        # 降压/降糖/抗凝药 × 无关病种
        for drug, scopes in DRUG_SCOPE.items():
            if drug in body and not any(s in name for s in scopes):
                problems["drug_scope_mismatch"].append(f"{name}({section}) ← {drug}")
        # 假 URL
        url = str(r.get("url") or "")
        if "corpus.med.local" in url:
            problems["fake_url"].append(name)
        # 骨折模板串味（非关节/骨病却含跛行/晨僵症状）
        symptoms = "；".join(str(v) for v in (r.get("symptom") or []))
        if section == "症状表现" and any(k in symptoms for k in ("跛行", "晨僵")) and not any(
                k in name for k in ("骨折", "关节炎", "股骨头", "强直", "痛风", "类风湿")):
            problems["smell_broken"].append(name)
        # 必填字段
        for field in REQUIRED_FIELDS:
            if not str(r.get(field) or "").strip():
                problems["missing_fields"].append(f"{name or r.get('doc_id','?')} 缺 {field}")
    for key, count in text_seen.items():
        if count > 1:
            dup_text_counter[key] = count
    problems["dup_text"] = [{"key": k, "count": c} for k, c in
                            dup_text_counter.most_common(20)]
    problems["dup_text_total"] = sum(c - 1 for c in dup_text_counter.values())
    for key in ("nsaid_pregnancy", "drug_scope_mismatch", "fake_url", "smell_broken", "missing_fields"):
        problems[key] = sorted(set(problems[key]))
    return problems


# 清洗只针对安全级真矛盾（临床明确禁忌/危险），临床可解释的邻近科室配药不自动改
SAFE_NSAAID_MARKS = PREGNANCY_MARKS  # NSAID × 妊娠/先兆流产/产后/哺乳
SAFE_SCOPE_DRUGS = ("缬沙坦", "氨氯地平", "美托洛尔", "硝苯地平", "替米沙坦", "厄贝沙坦", "氯沙坦",
                    "非洛地平", "吲达帕胺", "氢氯噻嗪", "呋塞米", "螺内酯", "比索洛尔",
                    "卡托普利", "依那普利", "贝那普利")  # 降压/利尿类，低血压病种禁用
SAFE_SCOPE_MARKS = ("低血压",)  # 低血压病种给降压药为明确矛盾


def fix(records: list[dict], problems: dict) -> dict:
    """按 doc_id 追加修正记录（不删旧行）；命中安全级矛盾时清出违禁药并落 Mongo。"""
    bad_ids, fixes, offender = set(), {"fake_url": 0, "safe_scope": 0}, {}
    for r in records:
        name, body = r.get("name", ""), [str(v) for v in (r.get("drug") or [])]
        bad_drugs = []
        if any(m in name for m in SAFE_NSAAID_MARKS):
            bad_drugs += [d for d in body if d in NSAIDS]
        if any(m in name for m in SAFE_SCOPE_MARKS):
            bad_drugs += [d for b in body for d in SAFE_SCOPE_DRUGS if d in b]
        bad_drugs = sorted(set(bad_drugs))
        # 已清洗记录的提示句若仍点名禁忌药（早期措辞），独立重写为类别化提示
        if r.get("review_status") == "cleaned_contraindication":
            name = r.get("name", "")
            note = str(r.get("clean_note") or "")
            kinds = []
            if any(d in SAFE_SCOPE_DRUGS for d in note):
                kinds.append("降压利尿类")
            if any(d in NSAIDS for d in note):
                kinds.append("解热镇痛类")
            if kinds:
                kind_text = "、".join(kinds) + "药品"
                new_record = {**r}
                changed = False
                for field in ("desc", "interaction"):
                    text = str(new_record.get(field) or "")
                    if text and (any(d in text for d in NSAIDS) or any(d in text for d in SAFE_SCOPE_DRUGS)):
                        new_record[field] = (f"{name}的用药需由医生评估：请明确病因后在医生指导下规范治疗，"
                                             f"避免自行使用{kind_text}。")
                        changed = True
                if changed:
                    bad_ids.add(r["doc_id"])
                    offender[r["doc_id"]] = new_record
                    fixes["note_rewrite"] = fixes.get("note_rewrite", 0) + 1
        if bad_drugs:
            new_drugs = [b for b in body if not any(d in b for d in bad_drugs)] or ["遵医嘱规范治疗"]
            # 类别化措辞：提示句不点名禁忌药，避免清洗后正文仍出现药名被检索召回
            kinds = []
            if any(d in SAFE_SCOPE_DRUGS for d in bad_drugs):
                kinds.append("降压利尿类")
            if any(d in NSAIDS for d in bad_drugs):
                kinds.append("解热镇痛类")
            kind_text = "、".join(kinds) + "药品"
            new_record = {**r, "drug": new_drugs,
                          "review_status": "cleaned_contraindication",
                          "clean_note": f"移除禁忌药：{'、'.join(bad_drugs)}"}
            # desc/interaction 文本句子含禁忌药时重写为不点名的类别化提示
            name = r.get("name", "")
            for field in ("desc", "interaction"):
                text = str(new_record.get(field) or "")
                if text and (any(d in text for d in bad_drugs)
                             or (r.get("review_status") == "cleaned_contraindication"
                                 and any(d in text for d in NSAIDS)
                                 or any(d in text for d in SAFE_SCOPE_DRUGS))):
                    new_record[field] = (f"{name}的用药需由医生评估：请明确病因后在医生指导下规范治疗，"
                                         f"避免自行使用{kind_text}。")
            bad_ids.add(r["doc_id"])
            offender[r["doc_id"]] = new_record
            fixes["safe_scope"] += 1
    if bad_ids:
        jsonl = ROOT / "data" / "corpus" / "clean_docs.jsonl"
        with jsonl.open("a", encoding="utf-8") as f:
            for doc_id in sorted(bad_ids):
                f.write(json.dumps(offender[doc_id], ensure_ascii=False) + "\n")
        fixes["corrected_docs"] = len(bad_ids)
        try:  # 两方案的清洗集合：B=clean_docs，A=clean_kb
            from pymongo import MongoClient, UpdateOne
            from config import MONGO_URI, MONGO_DB
            client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
            db = client[MONGO_DB]
            collection = db.clean_docs if (ROOT / "rag").exists() else db.clean_kb
            collection.bulk_write(
                [UpdateOne({"doc_id": i}, {"$set": offender[i]}, upsert=True) for i in sorted(bad_ids)])
            fixes["mongo_upserted"] = len(bad_ids)
        except Exception as exc:
            fixes["mongo_skip"] = f"{type(exc).__name__}: {exc}"
    return fixes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--side", choices=("a", "b", "auto"), default="auto")
    parser.add_argument("--fix", action="store_true", help="按 doc_id 追加修正记录（不删数据）")
    args = parser.parse_args()
    global ROOT
    ROOT = ROOT_BY_SIDE["b"] if args.side == "auto" else ROOT_BY_SIDE[args.side]
    sys.path.insert(0, str(ROOT))  # 修正记录需按方案各自的 config 读 Mongo
    (ROOT / "evaluation").mkdir(exist_ok=True)
    jsonl = ROOT / "data" / "corpus" / "clean_docs.jsonl"
    records = list(iter_clean(jsonl))
    unique_ids = {r.get("doc_id") for r in records}
    print(f"方案 {args.side}（{ROOT.name}）: JSONL 行数 {len(records)}，唯一 doc_id {len(unique_ids)}")
    problems = audit(records)
    print(json.dumps({k: (v if not isinstance(v, list) else v[:8] + ([f"...共{len(v)}条"] if len(v) > 8 else []))
                      for k, v in problems.items()}, ensure_ascii=False, indent=2))
    report = ROOT / "evaluation" / "data_quality_report.json"
    report.write_text(json.dumps({"rows": len(records), "unique_doc_ids": len(unique_ids),
                                  "problems": problems}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告已写入 {report}")
    if args.fix:
        print(json.dumps(fix(records, problems), ensure_ascii=False))


if __name__ == "__main__":
    main()
