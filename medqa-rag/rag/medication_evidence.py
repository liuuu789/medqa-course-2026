"""用药问题从已核对原文构建临时表，证据与药品一一对应。"""
from __future__ import annotations

import re
from collections import defaultdict

import pymongo.errors

from kb.authority import records as authority_records
from rag.store import mongo

REQUEST = re.compile(r"(?:吃|服用|用|开|推荐|选|服|食).{0,8}(?:什么|哪些|哪种|哪类|咩|乜).{0,6}药"
                     r"|什么药|哪些药|哪种药|咩药|食咩|食乜|用药|推荐药|常用药|药物治疗")
TREATMENT_REQUEST = re.compile(REQUEST.pattern + r"|怎么治|怎样治|如何治|治疗方案")
PRODUCT_REQUEST = re.compile(r"厂家|生产企业|厂商|上市时间|上市日期|哪年上市|批准文号|用法|用量|怎么吃")
MISSING_DISPLAY = re.compile(r"暂无公开(?:厂家|权威)数据|资料未提供|API未收录|(?<=[：:| ])未收录(?=\s|[。；|]|$)")


def load_sources(query):
    try:
        return list(mongo().agent_medication_sources.find(query).sort([("priority", 1), ("_id", 1)]))
    except pymongo.errors.PyMongoError:
        return []


def card(row, drug=""):
    return {"title": row["title"], "section": row.get("section") or "核对原文",
            "source_name": row.get("publisher") or row["title"], "source_url": row["source_url"],
            "source_hash": row["source_hash"], "retrieved_at": row.get("retrieved_at"),
            "published_at": row.get("published_at"), "text": row.get("summary", ""),
            "source_excerpt": row.get("source_excerpt", ""),
            "source_kind": row["kind"], "drug_name": drug, "is_authority": True,
            "review_status": "source_checked", "chunk_id": row["_id"]}


def result(answer, evidence, rows=(), status="ok"):
    return {"status": status, "source_mode": "authoritative", "mode": "table_extractive" if rows else "extractive",
            "answer": answer, "evidence": evidence, "drug_summary": list(rows),
            "table_ready": bool(rows), "table_rows": len(rows),
            "citations": len({int(n) for n in re.findall(r"\[(\d+)\]", answer)}),
            "confidence": 0.0}


def render_table(rows):
    table = ["| 药品名称 | 生产厂家 | 规格/剂型 | 用法或适用范围 | 原文依据 |",
             "| --- | --- | --- | --- | --- |"]
    for row in rows:
        def cell(key):
            return re.sub(r"\s+", " ", str(row[key])).replace("|", "｜")
        fields = [cell(key) for key in ("name", "manufacturer", "dosage_form", "usage", "reference")]
        table.append("| " + " | ".join(fields) + " |")
    return "\n".join(table)


def authority_rows(condition):
    for item in authority_records():
        if (not item.get("source_hash") or item.get("review_status") != "source_checked"
                or condition != item.get("name")):
            continue
        fact = item.get("facts", {}).get("drug", {})
        drugs = fact.get("values", [])
        for index, drug in enumerate(drugs):
            yield {"_id": f"{item['source_id']}-drug-{index}", "drug": drug,
                   "kind": "guidance", "section": "治疗资料", "priority": index,
                   "title": item["title"], "publisher": item.get("publisher"),
                   "source_url": item["url"], "source_hash": item["source_hash"],
                   "published_at": item.get("published_at"), "summary": fact.get("text", ""),
                   "usage": fact.get("text") if len(drugs) == 1 else None}


def profile(question, drugs):
    if len(drugs) != 1 or not PRODUCT_REQUEST.search(question):
        return None
    name = drugs[0]
    sources = load_sources({"drug": name, "kind": "product"})
    matches = [source for source in sources if any(value and value in question
               for value in (source.get("brand_name"), source.get("name"), source.get("registration_id")))]
    if not matches:
        return result(f"{name}有不同剂型和生产企业。请提供包装上的商品名、剂型或批准文号，以核对具体产品。",
                      [], status="clarify")
    cards, lines = [], []
    for row in matches[:4]:
        evidence = card(row, row["name"])
        evidence.update(generic_name=name, manufacturer=row.get("manufacturer"),
                        dosage_form=row.get("dosage_form"), launch_date=row.get("launch_date"))
        cards.append(evidence)
        fields = [f"生产厂家 {row['manufacturer']}" if row.get("manufacturer") else "生产厂家详见说明书",
                  f"规格 {row['dosage_form']}" if row.get("dosage_form") else "规格详见说明书",
                  f"上市时间 {row['launch_date']}" if row.get("launch_date") else "上市时间详见产品注册资料"]
        if row.get("registration_id"):
            fields.append(row["registration_id"])
        product = f"{row['brand_name']}（{row['name']}）" if row.get("brand_name") else row["name"]
        lines.append(product + " · " + " · ".join(fields) + f" [{len(cards)}]")
    return result("\n\n".join(lines), cards)


def medication_answer(question, entities, entity_dict, *, condition=""):
    typed = [(name, (entity_dict.get(name) or {}).get("type")) for name in entities
             if isinstance(entity_dict.get(name), dict)]
    drugs = [name for name, label in typed if label == "Drug"]
    if not condition:
        if answer := profile(question, drugs):
            return answer
        if drugs or not REQUEST.search(question):
            return None
        diseases = [name for name, label in typed if label == "Disease" and name in question]
        if not diseases and "感冒" in question and "普通感冒" in entities:
            diseases = ["普通感冒"]
        symptoms = [name for name, label in typed if label == "Symptom" and name in question]
        if ("过敏" in question and not diseases) or len(diseases) > 1:
            return result("请补充医生确认的疾病或具体表现，例如过敏性鼻炎、荨麻疹，并说明是否有呼吸困难或面唇肿胀。",
                          [], status="clarify")
        condition = "小腿抽筋" if "小腿抽筋" in question else next(iter(diseases or symptoms), "")
        if not condition:
            return result("请补充具体病名、症状或药品名称，方便核对适用范围。", [], status="clarify")
    records = load_sources({"$or": [{"disease": condition}, {"conditions": condition}],
                            "kind": {"$in": ["guideline", "manual", "guidance"]}})
    if guidance := next((row for row in records if row["kind"] == "guidance" and not row.get("drug")), None):
        return result(f"{guidance['summary']} [1]", [card(guidance)])

    guides = [record for record in records if record["kind"] == "guideline"]
    guides.extend(authority_rows(condition))
    manuals = {}
    for row in records:
        if row["kind"] == "manual":
            manuals.setdefault(row["drug"], row)
    if "预防" in question:
        guides = [row for row in guides if "预防" in row["section"]]
        manuals = {}
    elif "急性" in question:
        guides = [row for row in guides if "急性" in row["section"]]
        manuals = {}
    guides.sort(key=lambda row: (0 if "急性" in row["section"] else 1 if "预防" in row["section"] else 2,
                                 row["priority"]))
    selected = guides + [row for drug, row in manuals.items() if not any(guide["drug"] == drug for guide in guides)]
    if not selected:
        return result(f"目前缺少可核对的{condition}用药原文。请让医生或药师结合病因与用药史判断。",
                      [], status="empty")
    groups, evidence, seen = defaultdict(list), [], set()
    # 指南优先。网页相关性和相邻病种不参与药品筛选。
    for row in selected:
        drug, section = row["drug"], row.get("section") or "说明书明确适应证"
        if section == "治疗资料" and (drug.endswith(("药", "药物", "类")) or "类药" in drug):
            continue
        if not drug or (drug, section) in seen or len(groups[section]) >= 3 or len(evidence) >= 8:
            continue
        if any(existing == drug for existing, _ in seen) and row["kind"] != "guideline":
            continue
        seen.add((drug, section))
        drug_card = card(row, drug)
        evidence.append(drug_card)
        refs = [len(evidence)]
        manual = manuals.get(drug) if row["kind"] != "manual" else row
        if manual and manual is not row:
            evidence.append(card(manual, drug))
            refs.append(len(evidence))
        usage = manual.get("usage") if manual else row.get("usage")
        usage = usage or "按适应证与具体制剂说明书核对"
        if row["kind"] == "manual":
            drug_card.update(generic_name=drug, manufacturer="详见说明书", usage=usage)
        groups[section].append({"name": (manual or {}).get("name") or drug,
                                "manufacturer": (manual or {}).get("manufacturer") or "详见说明书",
                                "dosage_form": (manual or {}).get("dosage_form") or "详见说明书",
                                "usage": usage, "reference": "".join(f"[{index}]" for index in refs)})
    rows = [row for group in groups.values() for row in group]
    if not rows:
        return result(f"原文仅给出{condition}的药物类别。具体产品及用法请由医生或药师核对。",
                      [card(guides[0])] if guides else [], status="empty")
    text = "\n\n".join(f"**{section}**\n\n{render_table(group)}" for section, group in groups.items())
    return result(text + "\n\n请由医生或药师核对适应证、禁忌证和具体产品用法。", evidence, rows)
