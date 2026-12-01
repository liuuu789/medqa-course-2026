# -*- coding: utf-8 -*-
"""方案A图谱清理：删除清洗判定为禁忌的「疾病→用药」边（NSAID×妊娠、降压药×低血压）。

清洗判定结果与方案B一致（evaluation/data_quality_audit.py 的 SAFE 规则）；
只在图上删除禁忌边，三元组 JSONL 与 Mongo 清洗数据保留不删（硬约束）。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from neo4j import GraphDatabase  # noqa: E402
from config import NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD  # noqa: E402

NSAIDS = {"布洛芬", "阿司匹林", "双氯芬酸", "双氯芬酸钠", "吲哚美辛", "萘普生", "芬必得", "拜阿司匹灵"}
BP_DRUGS = {"缬沙坦", "氨氯地平", "美托洛尔", "硝苯地平", "替米沙坦", "厄贝沙坦", "氯沙坦",
            "非洛地平", "吲达帕胺", "氢氯噻嗪", "呋塞米", "螺内酯", "比索洛尔",
            "卡托普利", "依那普利", "贝那普利"}
SAFE_DISEASES = ("妊娠", "先兆流产", "产后", "哺乳", "低血压")

JSONL = Path(__file__).resolve().parent.parent / "data" / "corpus" / "clean_docs.jsonl"


def main() -> None:
    latest: dict[str, dict] = {}
    with JSONL.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                record = json.loads(line)
                latest[record["doc_id"]] = record
    # 修正记录的病种 × 被移除的禁忌药
    pairs: set[tuple[str, str]] = set()
    for record in latest.values():
        name = record.get("name", "")
        if record.get("review_status") != "cleaned_contraindication":
            continue
        note = record.get("clean_note", "").replace("移除禁忌药：", "")
        for drug in note.split("、"):
            drug = drug.strip()
            if drug:
                pairs.add((name, drug))
    if not pairs:
        print("无待清理边")
        return
    driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    deleted = 0
    with driver.session() as session:
        for disease, drug in sorted(pairs):
            result = session.run(
                "MATCH (d:Disease {name:$d})-[r]->(m) "
                "WHERE (m:Medicine OR m:Drug) AND m.name=$m DELETE r RETURN count(r) AS c",
                d=disease, m=drug)
            deleted += result.single()["c"]
    driver.close()
    print(f"图谱禁忌边已删除：{deleted} 条（病种×药 组合 {len(pairs)}）")


if __name__ == "__main__":
    main()
