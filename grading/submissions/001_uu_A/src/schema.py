"""图谱 Schema：标签、关系、属性的唯一来源。"""
from __future__ import annotations

LABELS = {
    "Disease": "疾病",
    "Drug": "药品",
    "Symptom": "症状",
    "Check": "检查",
    "Prevent": "预防",
}

RELATIONS = {
    "HAS_DRUG": {"target": "Drug", "field": "drug", "cn": "疾病-药品"},
    "HAS_SYMPTOM": {"target": "Symptom", "field": "symptom", "cn": "疾病-症状"},
    "NEED_CHECK": {"target": "Check", "field": "check", "cn": "疾病-检查"},
    "PREVENTS": {"target": "Prevent", "field": "prevent", "cn": "疾病-预防"},
    "HAS_COMPLICATION": {"target": "Symptom", "field": "complication", "cn": "疾病-并发症"},
    "INTERACTS_WITH": {"target": "Drug", "field": "interaction_drug", "cn": "药品-相互作用"},
    "ALIAS_OF": {"target": "Disease", "field": "alias", "cn": "别名"},
}

PROPS = ["name", "alias", "desc", "type", "source", "dept", "risk_level"]

CONSTRAINTS = {
    "Disease": "disease_name",
    "Drug": "drug_name",
    "Symptom": "symptom_name",
    "Check": "check_name",
    "Prevent": "prevent_name",
}


def constraint_statements() -> list[str]:
    return [
        f"CREATE CONSTRAINT {name}_uniq IF NOT EXISTS FOR (n:{label}) REQUIRE n.name IS UNIQUE"
        for label, name in CONSTRAINTS.items()
    ]
