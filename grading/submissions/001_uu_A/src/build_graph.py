"""Neo4j 建图、质量审计与修复。全部写操作使用参数化 Cypher。"""
from __future__ import annotations

import argparse
import json
import logging
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from neo4j import GraphDatabase

import schema
from assets import JUNK_DRUG_HINTS, extract_triples
from config import DICT_PATH, LOG_DIR, NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER
from ingest import load_clean_records

ERROR_LOG = LOG_DIR / "build_error.log"

# 人工核对修正：覆盖教学语料中的错误关联。重建时先删旧边再写入，保证增量重建不会回退。
CURATED_DISEASES = {
    "失眠": {
        "dept": "神经内科",
        "symptom": ("入睡困难", "睡眠浅易醒", "早醒", "日间疲劳", "注意力下降"),
        "drug": ("褪黑素", "唑吡坦", "右佐匹克隆"),
        "prevent": ("规律作息", "睡前避免咖啡因和酒精", "卧室保持安静昏暗",
                    "白天适度运动", "睡前1小时减少屏幕使用"),
    },
    "急性鼻炎": {
        "dept": "耳鼻喉科",
        "symptom": ("鼻塞", "清水样鼻涕", "连续打喷嚏", "鼻痒", "咽痛", "低热"),
        "drug": (),
        "prevent": ("勤洗手", "避免受凉", "保持室内通风", "多饮水休息", "避免接触感冒患者"),
    },
}
CURATED_FIELDS = {"HAS_SYMPTOM": "symptom", "HAS_DRUG": "drug", "PREVENTS": "prevent"}

logger = logging.getLogger("build_graph")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "build_graph.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def driver():
    return GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD),
                                connection_timeout=5, max_connection_lifetime=60)


def _count(driver_obj) -> dict:
    with driver_obj.session() as s:
        nodes = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
        rels = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
        by_label = {rec["label"]: rec["c"] for rec in s.run(
            "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS c").data()}
        by_rel = {rec["rel"]: rec["c"] for rec in s.run(
            "MATCH ()-[r]->() RETURN type(r) AS rel, count(*) AS c").data()}
    return {"nodes": nodes, "relationships": rels, "by_label": by_label, "by_rel": by_rel}


def _aggregate_diseases(records: list[dict]) -> list[dict]:
    merged: dict[str, dict] = {}
    skipped: list[str] = []
    for rec in records:
        name = rec.get("name")
        if not name:
            skipped.append(str(rec.get("doc_id") or rec.get("title") or "unknown"))
            continue
        item = merged.setdefault(name, {
            "name": name, "dept": rec.get("dept", ""), "desc": "", "plan": "", "cycle": "", "source": rec.get("source", ""),
            "url": rec.get("url", ""), "risk_level": "低",
            "symptom": set(), "drug": set(), "check": set(), "prevent": set(), "complication": set(),
        })
        if not item["desc"] and rec.get("desc"):
            item["desc"] = rec["desc"]
        for prop in ("plan", "cycle"):
            if not item[prop] and rec.get(prop):
                item[prop] = rec[prop]
        for field in ("symptom", "drug", "check", "prevent", "complication"):
            item[field].update(rec.get(field) or [])
    out = []
    for item in merged.values():
        item = dict(item)
        for field in ("symptom", "drug", "check", "prevent", "complication"):
            item[field] = sorted(item[field])
        out.append(item)
    if skipped:
        stamp = datetime.now().isoformat(timespec="seconds")
        with ERROR_LOG.open("a", encoding="utf-8") as fp:
            for doc_id in skipped:
                fp.write(f"{stamp}\tskip_missing_name\tdoc_id={doc_id}\n")
    return out


def _disease_whitelist() -> set[str]:
    """只给词典认可的疾病建 MENTIONS，避免把药名/章节标题建成疾病节点。"""
    try:
        data = json.loads(Path(DICT_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {name for name, meta in data.items()
            if isinstance(meta, dict) and meta.get("type") == "Disease"}


def _write_documents(session, records: list[dict], names: set[str]) -> int:
    """溯源层：每篇清洗语料一个 Document 节点，命中词典疾病时连 MENTIONS。"""
    rows = [{"doc_id": str(rec.get("doc_id") or ""), "title": rec.get("title", ""),
             "url": rec.get("url", ""), "source": rec.get("source", ""),
             "crawl_time": rec.get("crawl_time", ""), "name": str(rec.get("name") or "")}
            for rec in records if rec.get("doc_id")]
    session.run("CREATE INDEX document_doc_id IF NOT EXISTS FOR (d:Document) ON (d.doc_id)")
    written = 0
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        session.run(
            """
            UNWIND $rows AS row
            MERGE (d:Document {doc_id: row.doc_id})
            SET d.title = row.title, d.url = row.url, d.source = row.source,
                d.crawl_time = row.crawl_time
            FOREACH (_ IN CASE WHEN row.name IN $names THEN [1] ELSE [] END |
                MERGE (dis:Disease {name: row.name})
                MERGE (d)-[:MENTIONS]->(dis)
            )
            """,
            rows=chunk, names=list(names))
        written += len(chunk)
    return written


def _apply_curated(diseases: list[dict], triples: dict[tuple, dict]) -> None:
    """用人工核对内容替换指定疾病的症状/药物/预防三元组，缺节点时补疾病行。"""
    by_name = {row["name"]: row for row in diseases}
    for name, override in CURATED_DISEASES.items():
        row = by_name.get(name)
        if row is None:
            row = {"name": name, "dept": override["dept"], "desc": "", "plan": "", "cycle": "",
                   "source": "人工核对基础库", "url": "", "risk_level": "低",
                   "symptom": [], "drug": [], "check": [], "prevent": [], "complication": []}
            diseases.append(row)
            by_name[name] = row
        row["dept"] = row.get("dept") or override["dept"]
        row["source"] = "人工核对基础库"
        for relation, field in CURATED_FIELDS.items():
            stale = [key for key in triples if key[0] == relation and key[1] == name]
            for key in stale:
                triples.pop(key)
            for target in override.get(field, ()):
                triples[(relation, name, target)] = {"relation": relation, "source": name,
                                                     "target": target, "source_url": "",
                                                     "source_doc": "curated_override"}
            row[field] = sorted(set(override.get(field, ())))


def _prune_curated(session) -> None:
    """删除被人工修正覆盖的旧边，并清理因此失去连接的孤立目标节点。"""
    for name, override in CURATED_DISEASES.items():
        for relation, field in CURATED_FIELDS.items():
            keep = list(override.get(field, ()))
            removed = [row["name"] for row in session.run(
                f"MATCH (d:Disease {{name:$name}})-[r:{relation}]->(b) "
                "WHERE NOT b.name IN $keep RETURN b.name AS name", name=name, keep=keep)]
            if not removed:
                continue
            session.run(f"MATCH (d:Disease {{name:$name}})-[r:{relation}]->(b) "
                        "WHERE NOT b.name IN $keep DELETE r", name=name, keep=keep).consume()
            target = schema.RELATIONS[relation]["target"]
            session.run(f"MATCH (b:{target}) WHERE b.name IN $removed AND NOT (b)--() DELETE b",
                        removed=removed).consume()


def _prune_junk_drugs(session) -> None:
    """删除历史上把提示句当药名的错误节点与边。"""
    names = [row["name"] for row in session.run(
        "MATCH (:Disease)-[:HAS_DRUG]->(d:Drug) "
        "WHERE ANY(hint IN $hints WHERE d.name CONTAINS hint) RETURN DISTINCT d.name AS name",
        hints=list(JUNK_DRUG_HINTS))]
    if not names:
        return
    session.run("MATCH (:Disease)-[r:HAS_DRUG]->(d:Drug) WHERE d.name IN $names DELETE r",
                names=names).consume()
    session.run("MATCH (d:Drug) WHERE d.name IN $names AND NOT (d)--() DELETE d",
                names=names).consume()


def build(records: list[dict] | None = None, clear: bool = False) -> dict:
    records = records if records is not None else load_clean_records()
    diseases = _aggregate_diseases(records)
    triples: dict[tuple, dict] = {}
    for rec in records:
        for t in extract_triples(rec):
            triples[(t["relation"], t["source"], t["target"])] = t
    _apply_curated(diseases, triples)

    drv = driver()
    before = _count(drv)
    with drv.session() as s:
        for stmt in schema.constraint_statements():
            s.run(stmt)
        if clear:
            s.run("MATCH (n) DETACH DELETE n")

        # 疾病节点先建，避免 MERGE 时丢失属性
        s.run(
            """
            UNWIND $rows AS row
            MERGE (d:Disease {name: row.name})
            SET d.dept = row.dept, d.desc = row.desc, d.source = row.source,
                d.url = row.url, d.risk_level = row.risk_level, d.plan = row.plan, d.cycle = row.cycle
            """,
            rows=diseases,
        )

        grouped: dict[str, list[dict]] = defaultdict(list)
        for t in triples.values():
            grouped[t["relation"]].append(t)

        for relation, rows in grouped.items():
            if relation not in schema.RELATIONS:
                continue
            target_label = schema.RELATIONS[relation]["target"]
            source_label = "Drug" if relation == "INTERACTS_WITH" else "Disease"
            cypher = f"""
            UNWIND $rows AS row
            MATCH (a:{source_label} {{name: row.source}})
            MERGE (b:{target_label} {{name: row.target}})
            MERGE (a)-[r:{relation}]->(b)
            SET r.source_url = row.source_url, r.source_doc = row.source_doc, r.desc = coalesce(row.desc, '')
            """
            for i in range(0, len(rows), 500):
                s.run(cypher, rows=rows[i:i + 500])
        _prune_curated(s)
        _prune_junk_drugs(s)
        documents = _write_documents(s, records, _disease_whitelist())
    after = _count(drv)
    drv.close()

    stats = {
        "records": len(records), "diseases": len(diseases), "unique_triples": len(triples),
        "documents": documents,
        "before": before, "after": after,
        "new_nodes": after["nodes"] - before["nodes"],
        "new_relationships": after["relationships"] - before["relationships"],
    }
    (LOG_DIR / "build_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("build done %s", stats)
    return stats


def audit() -> dict:
    drv = driver()
    queries = {
        "duplicate_disease": "MATCH (n:Disease) WITH n.name AS name, count(*) AS c WHERE c > 1 RETURN name, c LIMIT 50",
        "orphan_nodes": "MATCH (n) WHERE NOT (n)--() RETURN labels(n)[0] AS label, n.name AS name LIMIT 50",
        "reverse_relation": "MATCH (a)-[r]->(b) WHERE type(r) <> 'INTERACTS_WITH' AND NOT a:Disease RETURN type(r) AS rel, a.name AS a, b.name AS b LIMIT 50",
        "garbled_name": "MATCH (n) WHERE n.name CONTAINS '??' OR n.name CONTAINS '<' OR trim(n.name) = '' RETURN labels(n)[0] AS label, n.name AS name LIMIT 50",
        "isolated_drug": "MATCH (n:Drug) WHERE NOT (n)--() RETURN n.name AS name LIMIT 50",
    }
    result = {}
    with drv.session() as s:
        for key, q in queries.items():
            result[key] = s.run(q).data()
        result["duplicates_by_label"] = {}
        for label in schema.LABELS:
            result["duplicates_by_label"][label] = s.run(
                f"MATCH (n:{label}) WITH n.name AS name, count(*) AS c WHERE c>1 RETURN name,c LIMIT 50").data()
        result["total_nodes"] = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
        result["total_relationships"] = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
    drv.close()
    return result


def repair() -> dict:
    """保留关系属性合并重复节点，修复反向边，删除乱码及孤立节点。"""
    drv = driver()
    fixed = {"duplicates_merged": 0, "garbled_deleted": 0, "orphans_deleted": 0, "reverse_fixed": 0}
    with drv.session() as session:
        for label in schema.LABELS:
            groups = session.run(
                f"MATCH (n:{label}) WITH n.name AS name, collect(elementId(n)) AS ids "
                "WHERE size(ids) > 1 RETURN name, ids").data()
            for group in groups:
                keep = group["ids"][0]
                for duplicate in group["ids"][1:]:
                    def merge_duplicate(tx):
                        tx.run(f"MATCH (a:{label}), (b:{label}) WHERE elementId(a)=$keep AND elementId(b)=$duplicate "
                               "SET a += properties(b)", keep=keep, duplicate=duplicate).consume()
                        for relation in schema.RELATIONS:
                            for outgoing in (True, False):
                                match = f"(b)-[old:{relation}]->(other)" if outgoing else f"(other)-[old:{relation}]->(b)"
                                merge = f"(a)-[fresh:{relation}]->(other)" if outgoing else f"(other)-[fresh:{relation}]->(a)"
                                tx.run(f"MATCH (a:{label}), (b:{label}) WHERE elementId(a)=$keep AND elementId(b)=$duplicate "
                                       f"MATCH {match} MERGE {merge} SET fresh += properties(old)",
                                       keep=keep, duplicate=duplicate).consume()
                        tx.run("MATCH (n) WHERE elementId(n)=$duplicate DETACH DELETE n",
                               duplicate=duplicate).consume()
                    session.execute_write(merge_duplicate)
                    fixed["duplicates_merged"] += 1
        reverse = session.run(
            "MATCH (a)-[r]->(b:Disease) WHERE type(r) <> 'INTERACTS_WITH' AND NOT a:Disease "
            "RETURN elementId(r) AS rid, type(r) AS rel, b.name AS source, a.name AS target, properties(r) AS props").data()
        for row in reverse:
            relation = row["rel"]
            if relation not in schema.RELATIONS:
                continue
            target_label = schema.RELATIONS[relation]["target"]
            def reverse_edge(tx):
                result = tx.run(
                    f"MATCH (a:Disease {{name:$source}}), (b:{target_label} {{name:$target}}) "
                    f"MERGE (a)-[r:{relation}]->(b) SET r += $props RETURN count(r) AS c",
                    source=row["source"], target=row["target"], props=row["props"]).single()
                if result and result["c"]:
                    tx.run("MATCH ()-[r]->() WHERE elementId(r)=$rid DELETE r", rid=row["rid"]).consume()
                    return True
                return False
            fixed["reverse_fixed"] += int(session.execute_write(reverse_edge))
        result = session.run(
            "MATCH (n) WHERE n.name CONTAINS '??' OR n.name CONTAINS '<' "
            "OR n.name CONTAINS $replacement OR trim(n.name) = '' "
            "DETACH DELETE n RETURN count(*) AS c", replacement="\ufffd").single()
        fixed["garbled_deleted"] = result["c"] if result else 0
        result = session.run("MATCH (n) WHERE NOT (n)--() DELETE n RETURN count(*) AS c").single()
        fixed["orphans_deleted"] = result["c"] if result else 0
        for statement in schema.constraint_statements():
            session.run(statement).consume()
    drv.close()
    (LOG_DIR / "repair_stats.json").write_text(json.dumps(fixed, ensure_ascii=False, indent=2), encoding="utf-8")
    return fixed


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["build", "audit", "repair"], nargs="?", default="build")
    ap.add_argument("--clear", action="store_true")
    args = ap.parse_args()
    if args.action == "build":
        print(json.dumps(build(clear=args.clear), ensure_ascii=False, indent=2))
    elif args.action == "audit":
        print(json.dumps(audit(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(repair(), ensure_ascii=False, indent=2))
