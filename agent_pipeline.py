"""医药问答每日流水线。默认预演，--apply 写入图谱与结构化库。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SIDES = {"a": ROOT / "medqa-kg", "b": ROOT / "medqa-rag"}
LABELS = ("Disease", "Symptom", "Drug", "Check", "Prevent")
RELATIONS = {
    "HAS_SYMPTOM": ("Disease", "Symptom", "symptom"),
    "HAS_DRUG": ("Disease", "Drug", "drug"),
    "NEED_CHECK": ("Disease", "Check", "check"),
    "PREVENTS": ("Disease", "Prevent", "prevent"),
    "HAS_COMPLICATION": ("Disease", "Symptom", "complication"),
    "INTERACTS_WITH": ("Drug", "Drug", None),
    "ALIAS_OF": ("Disease", "Disease", None),
}
TREATMENT = {"治疗", "TREATS", "TREAT", "treats"}
BAD_NAME = re.compile(r"\?{2,}|\ufffd|[\x00-\x1f\x7f]|<[^>]*>")
JUNK_DRUG = re.compile(r"^(?:应在|请在|建议|及时|必要时|遵医嘱|无特效药|无需用药)|[。；，,]")
ACTIVE = {"active": {"$ne": False}, "review_status": {"$nin": ["pending", "rejected", "superseded"]}}
FALLBACK = "详见说明书"
PLACEHOLDERS = {"", "未知", "未收录", "资料未提供", "暂无公开厂家数据", "暂无公开权威数据",
                "通用名药品", "详见药品说明书", "见说明书原文"}
NON_SYNONYMS = {"中风", "糖尿病", "鼻炎", "扁桃体炎", "胰腺炎", "鼻窦炎", "支气管炎",
                "胃炎", "肠炎", "结肠炎", "流鼻涕", "鼻子不通", "胃疼", "胃痛", "胃不舒服",
                "皮肤痒", "腰疼", "脖子疼", "脖子痛", "牙疼", "耳朵疼", "上火", "血糖高",
                "心口疼", "头晕眼花", "起风团", "大便干", "尿酸高"}
DRUG_NON_SYNONYMS = {"施慧达", "泰诺", "扶他林"}


def name_of(value):
    if not isinstance(value, str) or BAD_NAME.search(value):
        return ""
    value = unicodedata.normalize("NFKC", value).strip()
    return "" if value.casefold() in {"", "null", "none", "nan"} else value


def names_of(value):
    return value if isinstance(value, list) else [value] if isinstance(value, str) else []


def canonical(value, mapping):
    seen = set()
    while value in mapping and value not in seen:
        seen.add(value)
        if mapping[value] == value:
            return value
        value = mapping[value]
    return min(seen) if value in seen else value


def aliases(path, excluded):
    return {name_of(k): name_of(v) for k, v in json.loads(path.read_text(encoding="utf-8-sig")).items()
            if k not in excluded and name_of(k) and name_of(v)}


def vocabulary(docs):
    vocab = defaultdict(set)
    for doc in docs:
        if name := name_of(doc.get("name")):
            vocab["Disease"].add(name)
        for _, label, field in RELATIONS.values():
            if field:
                vocab[label].update(filter(None, map(name_of, names_of(doc.get(field)))))
    return vocab


def merge_properties(items):
    """合并保留原来源及冲突值，供图谱查询追溯。"""
    items = list(items)
    merged = dict(items[0])
    if len(items) == 1:
        return merged
    provenance = set()
    for item in items:
        provenance.update(item.get("agent_provenance", []))
        fields = {key: value for key, value in item.items() if key != "agent_provenance"}
        if fields:
            provenance.add(json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str))
        for key, value in fields.items():
            if merged.get(key) in (None, "", []):
                merged[key] = value
    if provenance:
        merged["agent_provenance"] = sorted(provenance)
    return merged


def edge_properties(group):
    """一条逻辑边继续支持全部生效的权威版本和各出处。"""
    group = sorted(group, key=lambda edge: (
        edge["p"].get("kb_scope") != "authoritative" or edge["p"].get("active") is not True,
        bool(edge["p"].get("agent_quarantine")), edge["id"] if "id" in edge else ""))
    sources = set()
    for edge in group:
        props = edge["p"]
        sources.update(props.get("agent_authority_docs", []))
        if props.get("kb_scope") == "authoritative" and props.get("active") and props.get("source_doc"):
            sources.add(props["source_doc"])
        for entry in props.get("agent_provenance", []):
            source = json.loads(entry)
            if source.get("kb_scope") == "authoritative" and source.get("active") and source.get("source_doc"):
                sources.add(source["source_doc"])
    properties = merge_properties(edge["p"] for edge in group)
    if sources:
        properties["agent_authority_docs"] = sorted(sources)
    return properties


class Structured:
    def __init__(self, side, config):
        from pymongo import MongoClient

        self.config = config
        self.drugs = aliases(config.DRUG_ALIAS_PATH, DRUG_NON_SYNONYMS)
        self.terms = aliases(config.TERM_ALIAS_PATH, NON_SYNONYMS)
        self.db = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)[config.MONGO_DB]
        self.db.command("ping")
        self.raw = self.db["raw_kb" if side == "a" else "raw_docs"]
        self.clean = self.db["clean_kb" if side == "a" else "clean_docs"]
        self.sources = self.db.agent_medication_sources

    def documents(self):
        fields = {"name", "doc_id", "url", "source", "agent_original_names"}
        fields.update(field for _, _, field in RELATIONS.values() if field)
        return list(self.clean.find(ACTIVE, dict.fromkeys(fields, 1)))

    def normalize(self, label, value, vocab):
        name = name_of(value)
        if label == "Drug":
            return canonical(name, self.drugs)
        if label == "Disease":
            target = canonical(name, self.terms)
            return target if name not in vocab["Symptom"] or target in vocab["Disease"] else name
        if label == "Symptom":
            target = canonical(name, self.terms)
            if target in vocab[label] and target not in vocab["Disease"]:
                return target
        return name

    def counts(self, vocab, triples, observed_names):
        drugs = {value for value in vocab["Drug"] if not JUNK_DRUG.search(value)}
        return {
            "disease": len(vocab["Disease"]), "symptom": len(vocab["Symptom"]),
            "drug_entity": len({canonical(value, self.drugs) for value in drugs}),
            "drug_name": len(drugs | set(observed_names)), "triple": triples,
            "raw_docs": self.raw.count_documents({}), "clean_docs": self.clean.count_documents({}),
        }

    def clean_documents(self, apply, completion=False):
        from pymongo import UpdateOne

        docs = self.documents()
        vocab = vocabulary(docs)
        ops, redundant, bad = [], 0, 0
        for doc in docs:
            update = {}
            observed = set(doc.get("agent_original_names") or [])
            disease = doc.get("name")
            target = self.normalize("Disease", disease, vocab)
            if completion and not target:
                update.update(active=False, agent_quarantine="invalid_name")
                bad += 1
            elif not completion and target and target != disease:
                update["name"] = target
            for _, label, field in RELATIONS.values():
                if not field or field not in doc:
                    continue
                original = names_of(doc[field])
                if completion:
                    retained = [value for value in original if name_of(value)]
                else:
                    retained = list(dict.fromkeys(
                        self.normalize(label, value, vocab) if name_of(value) else str(value or "")
                        for value in original if label != "Drug" or not JUNK_DRUG.search(name_of(value))))
                    if label == "Drug":
                        observed.update(name_of(value) for value in original if name_of(value) in self.drugs)
                if retained != doc[field]:
                    update[field] = retained
                    redundant += len(original) - len(retained)
            if observed != set(doc.get("agent_original_names") or []):
                update["agent_original_names"] = sorted(observed)
            if update:
                guard = {key: doc[key] if key in doc else {"$exists": False}
                         for key in update if key not in {"active", "agent_quarantine"}}
                if update.get("active") is False:
                    guard["name"] = disease
                ops.append(UpdateOne({"_id": doc["_id"], **ACTIVE, **guard}, {"$set": update}))
        actual = 0
        if apply:
            for index in range(0, len(ops), 500):
                actual += self.clean.bulk_write(ops[index:index + 500], ordered=False).modified_count
        return {"documents_changed": actual if apply else len(ops), "values_removed": redundant,
                "invalid_documents_quarantined": bad, "concurrent_changes": len(ops) - actual if apply else 0}

    def publish(self, rows, apply):
        changed = attrs = 0
        for row in rows:
            old = self.sources.find_one({"_id": row["_id"]}) or {}
            if all(old.get(key) == value for key, value in row.items() if key != "retrieved_at"):
                continue
            changed += 1
            attrs += sum(bool(row.get(key)) and old.get(key) != row[key]
                         for key in ("manufacturer", "launch_date", "approval_date", "usage", "dosage_form"))
            if apply:
                self.sources.replace_one({"_id": row["_id"]}, row, upsert=True)
        return {"sources_changed": changed, "verified_attributes_completed": attrs}

    def verify_sources(self):
        from kb.authority import records as published_authority

        records = list(self.sources.find({}))
        diseases = {name_of(name) for name in self.clean.distinct("name", ACTIVE) if name_of(name)}
        covered = {name for row in records if row.get("drug")
                   for name in (row.get("conditions") or [row.get("disease")]) if name}
        covered.update(row["name"] for row in published_authority() if row.get("source_hash")
                       and row.get("review_status") == "source_checked"
                       and row.get("facts", {}).get("drug", {}).get("values"))
        return {"source_records": len(records),
                "source_integrity_errors": sum(not row.get("source_url") or not row.get("source_hash")
                                               or not row.get("source_fields") for row in records),
                "diseases_with_drug_evidence": len(diseases & covered),
                "diseases_needing_evidence": sorted(diseases - covered)}


class Graph(Structured):
    def __init__(self, side, config):
        from neo4j import GraphDatabase

        super().__init__(side, config)
        self.driver = GraphDatabase.driver(config.NEO4J_URI, auth=(config.NEO4J_USER, config.NEO4J_PASSWORD),
                                           connection_timeout=5)
        self.driver.verify_connectivity()

    @staticmethod
    def snapshot(tx):
        nodes = tx.run(
            "MATCH (n) WHERE any(label IN labels(n) WHERE label IN $labels) "
            "RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS p", labels=list(LABELS)).data()
        for node in nodes:
            node["label"] = next(label for label in LABELS if label in node["labels"])
        edges = tx.run(
            "MATCH (a)-[r]->(b) RETURN elementId(a) AS a, elementId(b) AS b, "
            "elementId(r) AS id, type(r) AS kind, properties(r) AS p").data()
        return nodes, edges

    def inventory(self):
        with self.driver.session() as session:
            nodes, edges = session.execute_read(self.snapshot)
            products = {row["name"] for row in session.run(
                "MATCH (d:Drug)-[:HAS_PRODUCT]->(p:DrugProduct) WHERE NOT coalesce(d.deprecated,false) "
                "UNWIND [p.name,p.brand_name] AS name RETURN DISTINCT name") if row["name"]}
        vocab = defaultdict(set)
        inactive = {node["id"] for node in nodes if node["p"].get("deprecated")}
        for node in nodes:
            if node["id"] not in inactive:
                vocab[node["label"]].add(name_of(node["p"].get("name")))
                if node["label"] == "Drug":
                    products.update(names_of(node["p"].get("agent_aliases")))
        for names in vocab.values():
            names.discard("")
        triples = Counter(edge["kind"] for edge in edges
                          if edge["kind"] not in {"MENTIONS", "HAS_PRODUCT"}
                          and edge["a"] not in inactive and edge["b"] not in inactive
                          and not edge["p"].get("agent_quarantine"))
        return {**self.counts(vocab, sum(triples.values()), products), "database": "Neo4j + MongoDB",
                "relations_by_type": dict(triples), "graph_relationships_total": len(edges),
                "document_mentions": sum(edge["kind"] == "MENTIONS" for edge in edges)}

    @staticmethod
    def update_nodes(tx, rows):
        tx.run("UNWIND $rows AS row MATCH (n) WHERE elementId(n)=row.id SET n += row.p", rows=rows).consume()

    @staticmethod
    def update_edges(tx, creates, deletes):
        tx.run(
            "UNWIND $rows AS row MATCH (a), (b) WHERE elementId(a)=row.a AND elementId(b)=row.b "
            "CREATE (a)-[r:$(row.kind)]->(b) SET r = row.p", rows=creates).consume()
        tx.run("UNWIND $ids AS id MATCH ()-[r]->() WHERE elementId(r)=id DELETE r", ids=deletes).consume()

    def dedupe(self, apply):
        def reconcile(tx):
            nodes, edges = self.snapshot(tx)
            by_id = {node["id"]: node for node in nodes}
            vocab, groups = defaultdict(set), defaultdict(list)
            for node in nodes:
                vocab[node["label"]].add(name_of(node["p"].get("name")))
            for node in nodes:
                label = node["label"]
                if name := self.normalize(label, node["p"].get("name"), vocab):
                    groups[label, name].append(node)
            remap, updates = {}, []
            for (label, name), group in groups.items():
                group.sort(key=lambda row: (row["p"].get("name") != name,
                                            bool(row["p"].get("deprecated")), row["id"]))
                keep, *duplicates = group
                remap.update((row["id"], keep["id"]) for row in duplicates)
                p = merge_properties(row["p"] for row in group)
                p["name"] = name
                if label == "Drug":
                    observed = {alias for row in group for alias in names_of(row["p"].get("agent_aliases"))}
                    observed.update(row["p"]["name"] for row in group if row["p"]["name"] != name)
                    if observed:
                        p["agent_aliases"] = sorted(observed)
                    if duplicates or keep["p"].get("name") != name:
                        # 以规范药名保留原节点属性，同义词商品的厂家不迁入通用名。
                        for field in ("manufacturer", "approval_date", "launch_date"):
                            p[field] = keep["p"].get(field) if keep["p"].get("name") == name else None
                if keep["p"].get("deprecated") and any(not row["p"].get("deprecated") for row in group):
                    p.update(deprecated=None, agent_orphan=None)
                if p != keep["p"]:
                    updates.append({"id": keep["id"], "p": p})
            edge_groups = defaultdict(list)
            deletes, creates = [], []
            junk = parallel = 0
            for edge in edges:
                a, b, kind = edge["a"], edge["b"], edge["kind"]
                drug = by_id.get(b, {}).get("p", {}).get("name")
                if kind == "HAS_DRUG" and isinstance(drug, str) and JUNK_DRUG.search(drug):
                    deletes.append(edge["id"])
                    junk += 1
                    continue
                target = remap.get(a, a), remap.get(b, b)
                if a != b and target[0] == target[1]:
                    deletes.append(edge["id"])
                    continue
                edge_groups[*target, kind].append(edge)
            for (a, b, kind), group in edge_groups.items():
                p = edge_properties(group)
                if len(group) == 1 and (a, b, p) == (group[0]["a"], group[0]["b"], group[0]["p"]):
                    continue
                if any(not row["p"].get("agent_quarantine") for row in group):
                    p.pop("agent_quarantine", None)
                creates.append({"a": a, "b": b, "kind": kind, "p": p})
                deletes.extend(row["id"] for row in group)
                parallel += len(group) - 1
            if apply and (remap or updates or deletes):
                self.update_edges(tx, creates, deletes)
                tx.run("UNWIND $ids AS id MATCH (n) WHERE elementId(n)=id DELETE n", ids=list(remap)).consume()
                self.update_nodes(tx, updates)
            return {"nodes_merged": len(remap), "nodes_updated": len(updates),
                    "junk_edges_removed": junk, "parallel_edges_removed": parallel}

        with self.driver.session() as session:
            result = session.execute_write(reconcile) if apply else session.execute_read(reconcile)
        return {**result, "structured": self.clean_documents(apply)}

    def complete(self, apply, rows):
        trusted = defaultdict(list)
        for row in rows:
            if row["kind"] == "guideline" and row.get("drug"):
                trusted["Drug", row["drug"]].append(
                    (row["disease"], "HAS_DRUG", row["_id"], row["source_url"]))
        # 症状只用来源登记事实中的明确关联。
        from kb.authority import records
        for row in records():
            if row.get("source_hash") and row.get("review_status") == "source_checked":
                for symptom in row.get("facts", {}).get("symptom", {}).get("values", []):
                    trusted["Symptom", symptom].append(
                        (row["name"], "HAS_SYMPTOM", row["doc_id"], row["url"]))

        def repair(tx):
            nodes, edges = self.snapshot(tx)
            invalid = {node["id"] for node in nodes if not name_of(node["p"].get("name"))}
            labels = {node["id"]: node["label"] for node in nodes if node["id"] not in invalid}
            diseases = {node["p"]["name"]: node["id"] for node in nodes
                        if labels.get(node["id"]) == "Disease" and not node["p"].get("deprecated")}
            degree = Counter()
            correct = defaultdict(list)
            fixes, quarantine, updates = [], [], []
            stats = Counter(reverse_fixed=0, treatment_edges_normalized=0, garbled_removed=len(invalid),
                            orphans_linked=0, orphans_soft_deleted=0, attrs_completed=0)
            for edge in edges:
                a, b, kind = edge["a"], edge["b"], edge["kind"]
                if a in invalid or b in invalid:
                    continue
                target_kind = "HAS_DRUG" if kind in TREATMENT else kind
                actual = labels.get(a), labels.get(b)
                if target_kind in RELATIONS:
                    expected = RELATIONS[target_kind][:2]
                    if actual == expected and target_kind == kind and not edge["p"].get("agent_quarantine"):
                        correct[a, b, kind].append(edge)
                    elif actual in (expected, expected[::-1]):
                        if actual != expected:
                            a, b = b, a
                            stats["reverse_fixed"] += 1
                        else:
                            stats["treatment_edges_normalized"] += 1
                        fixes.append((a, b, target_kind, edge))
                    else:
                        if not edge["p"].get("agent_quarantine"):
                            quarantine.append(edge["id"])
                        continue
                degree.update((a, b))
            links = defaultdict(list)
            for a, b, kind, edge in fixes:
                edges_for_link = links[a, b, kind]
                if not edges_for_link:
                    edges_for_link.extend(correct[a, b, kind])
                edges_for_link.append(edge)
            for node in nodes:
                node_id, label, p = node["id"], node["label"], node["p"]
                if node_id in invalid or label not in {"Drug", "Symptom"}:
                    continue
                update = {}
                if not degree[node_id]:
                    matches = {row[0]: row for row in trusted[label, p["name"]] if row[0] in diseases}
                    if len(matches) == 1:
                        disease, kind, doc, url = next(iter(matches.values()))
                        links[diseases[disease], node_id, kind].append({"p": {"source_url": url, "source_doc": doc}})
                        update.update(deprecated=None, agent_orphan=None)
                        stats["orphans_linked"] += 1
                    elif not p.get("deprecated"):
                        update.update(deprecated=True, agent_orphan=True)
                        stats["orphans_soft_deleted"] += 1
                elif p.get("agent_orphan"):
                    update.update(deprecated=None, agent_orphan=None)
                if label == "Drug" and not update.get("deprecated", p.get("deprecated")):
                    for field in ("manufacturer", "launch_date"):
                        value = p.get(field)
                        if not value or value in PLACEHOLDERS:
                            update[field] = FALLBACK
                            stats["attrs_completed"] += 1
                if update:
                    updates.append({"id": node_id, "p": update})
            stats["invalid_edges_quarantined"] = len(quarantine)
            if apply:
                tx.run("UNWIND $ids AS id MATCH (n) WHERE elementId(n)=id DETACH DELETE n",
                       ids=list(invalid)).consume()
                tx.run("UNWIND $ids AS id MATCH ()-[r]->() WHERE elementId(r)=id SET r.agent_quarantine=$reason",
                       ids=quarantine, reason="invalid_endpoint_types").consume()
                self.update_nodes(tx, updates)
                self.update_edges(tx,
                    [{"a": a, "b": b, "kind": kind,
                      "p": {k: v for k, v in edge_properties(group).items()
                            if k != "agent_quarantine"}}
                     for (a, b, kind), group in links.items()],
                    [edge["id"] for group in links.values() for edge in group if "id" in edge])
                products = [{key: row.get(key) for key in ("_id", "drug", "registration_id", "name",
                             "brand_name", "manufacturer", "dosage_form", "launch_date", "approval_date",
                             "source_url", "source_hash")} for row in rows if row["kind"] == "product"]
                tx.run(
                    "UNWIND $rows AS row MATCH (d:Drug {name:row.drug}) WHERE NOT coalesce(d.deprecated,false) "
                    "MERGE (p:DrugProduct {source_id:row._id}) SET p += row "
                    "MERGE (d)-[:HAS_PRODUCT]->(p)", rows=products).consume()
                verified = [{"disease": disease, "drug": row["drug"], "url": row["source_url"],
                             "source_id": row["_id"], "hash": row["source_hash"]}
                            for row in rows if row["kind"] in {"guideline", "manual"} and row.get("drug")
                            for disease in row.get("conditions") or [row["disease"]]]
                tx.run(
                    "UNWIND $rows AS row MATCH (d:Disease {name:row.disease}) "
                    "WHERE NOT coalesce(d.deprecated,false) "
                    "MERGE (n:Drug {name:row.drug}) SET n.deprecated=null, n.agent_orphan=null "
                    "MERGE (d)-[r:HAS_DRUG]->(n) "
                    "ON CREATE SET r.source_url=row.url, r.source_doc=row.source_id "
                    "SET r.agent_source_hash=row.hash, r.agent_quarantine=null "
                    "SET n.manufacturer=coalesce(n.manufacturer,$fallback), "
                    "n.launch_date=coalesce(n.launch_date,$fallback)",
                    rows=verified, fallback=FALLBACK).consume()
            return dict(stats)

        with self.driver.session() as session:
            result = session.execute_write(repair) if apply else session.execute_read(repair)
        return {**result, **self.publish(rows, apply), "structured": self.clean_documents(apply, True)}

    def verify(self):
        with self.driver.session() as session:
            nodes, edges = session.execute_read(self.snapshot)
        active = {node["id"]: node for node in nodes if not node["p"].get("deprecated")}
        names = Counter((node["label"], name_of(node["p"].get("name"))) for node in active.values())
        edges = [edge for edge in edges if not edge["p"].get("agent_quarantine")]
        degree = Counter(node_id for edge in edges for node_id in (edge["a"], edge["b"]))
        keys = Counter((row["a"], row["b"], row["kind"]) for row in edges)
        return {"duplicate_nodes": sum(n - 1 for n in names.values() if n > 1),
                "parallel_edges": sum(n - 1 for n in keys.values() if n > 1),
                "invalid_names": sum(n for (_, name), n in names.items() if not name),
                "invalid_directions": sum((active[edge["a"]]["label"], active[edge["b"]]["label"]) !=
                                          RELATIONS[edge["kind"]][:2] for edge in edges if edge["kind"] in RELATIONS
                                          and edge["a"] in active and edge["b"] in active),
                "active_orphans": sum(not degree[node_id] for node_id, node in active.items()
                                      if node["label"] in {"Drug", "Symptom"}), **self.verify_sources()}


def chunk_key(payload):
    if not payload.get("text") or not payload.get("doc_id"):
        return None
    fields = {key: value for key, value in payload.items()
              if key not in {"_id", "chunk_id", "chunk_index", "content_hash", "agent_duplicate_of"}}
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


class Vector(Structured):
    def __init__(self, side, config):
        from rag.store import qdrant

        super().__init__(side, config)
        self.vector = qdrant()
        self.collections = [name for name in dict.fromkeys((config.COLLECTION, config.AUTHORITY_COLLECTION))
                            if self.vector.collection_exists(name)]

    def inventory(self):
        docs = self.documents()
        triples = {(kind, name_of(doc["name"]), name_of(value))
                   for doc in docs if name_of(doc.get("name"))
                   for kind, (_, _, field) in RELATIONS.items() if field
                   for value in names_of(doc.get(field)) if name_of(value)}
        observed = {name for doc in docs for name in names_of(doc.get("agent_original_names"))}
        for product in self.sources.find({"kind": "product"}, {"name": 1, "brand_name": 1}):
            observed.update(filter(None, (product.get("name"), product.get("brand_name"))))
        return {**self.counts(vocabulary(docs), len(triples), observed), "database": "MongoDB + Qdrant",
                "triple_definition": "清洗库五类显式病例关系去重后的三元组",
                "chunk_docs": self.db.chunk_kb.count_documents({}),
                "qdrant_points": {name: self.vector.count(name, exact=True).count for name in self.collections}}

    def points(self, collection):
        from qdrant_client.http import models as qm

        inactive = [qm.FieldCondition(key="active", match=qm.MatchValue(value=False)),
                    qm.FieldCondition(key="review_status", match=qm.MatchAny(any=["pending", "superseded", "rejected"]))]
        offset = None
        while True:
            points, offset = self.vector.scroll(collection, offset=offset, limit=512, with_vectors=False,
                                                scroll_filter=qm.Filter(must_not=inactive))
            yield from points
            if offset is None:
                break

    def chunk_changes(self, items, mapping):
        seen = {}
        for key, payload in items:
            original = names_of(payload.get("entities"))
            entities = list(dict.fromkeys(canonical(name, mapping)
                                          for raw in original if (name := name_of(raw))))
            update = {"entities": entities} if original != entities else {}
            signature = chunk_key({**payload, **update})
            duplicate = signature in seen
            if duplicate:
                update.update(active=False, agent_duplicate_of=str(seen[signature]))
            elif signature:
                seen[signature] = key
            if update:
                yield key, update, duplicate

    def dedupe(self, apply):
        from pymongo import UpdateOne
        from qdrant_client.http import models as qm

        result = self.clean_documents(apply)
        mapping = {**self.terms, **self.drugs}
        chunks = self.db.chunk_kb
        mongo_changes = list(self.chunk_changes(((row["_id"], row) for row in chunks.find(ACTIVE).sort("_id")), mapping))
        if apply and mongo_changes:
            chunks.bulk_write(
                [UpdateOne({"_id": key, **ACTIVE}, {"$set": update}) for key, update, _ in mongo_changes],
                ordered=False)
        duplicates = updated = 0
        for collection in self.collections:
            batch = []
            for key, update, duplicate in self.chunk_changes(
                    ((point.id, point.payload or {}) for point in self.points(collection)), mapping):
                duplicates += duplicate
                updated += not duplicate
                if apply:
                    batch.append(qm.SetPayloadOperation(set_payload=qm.SetPayload(payload=update, points=[key])))
                    if len(batch) == 250:
                        self.vector.batch_update_points(collection, batch, wait=True)
                        batch.clear()
            if batch:
                self.vector.batch_update_points(collection, batch, wait=True)
        return {**result, "mongo_duplicate_chunks": sum(duplicate for _, _, duplicate in mongo_changes),
                "vector_duplicate_chunks": duplicates, "vector_entities_updated": updated}

    def complete(self, apply, rows):
        result = self.publish(rows, apply)
        products = {row["registration_id"]: row for row in self.sources.find({"kind": "product"})
                    if row.get("registration_id")}
        products.update({row["registration_id"]: row for row in rows
                         if row["kind"] == "product" and row.get("registration_id")})
        attrs = 0
        for collection in self.collections:
            for point in self.points(collection):
                payload = point.payload or {}
                if not payload.get("drug_name"):
                    continue
                product = products.get(payload.get("registration_id") or payload.get("approval_no"), {})
                update = {}
                provenance = dict(payload.get("agent_source_fields") or {})
                for field in ("manufacturer", "launch_date"):
                    value = payload.get(field)
                    verified = product.get(field)
                    if verified and (not value or value in PLACEHOLDERS or value == FALLBACK):
                        update[field] = verified
                        provenance[field] = {"url": product["source_url"], "hash": product["source_hash"]}
                    elif not value or value in PLACEHOLDERS:
                        update[field] = FALLBACK
                if update:
                    attrs += len(update)
                    if apply:
                        if provenance:
                            update["agent_source_fields"] = provenance
                        self.vector.set_payload(collection, update, [point.id], wait=True)
        return {**result, "attrs_completed": attrs, "structured": self.clean_documents(apply, True)}

    def verify(self):
        invalid = duplicate = 0
        for collection in self.collections:
            keys = Counter()
            for point in self.points(collection):
                payload = point.payload or {}
                if key := chunk_key(payload):
                    keys[key] += 1
                invalid += sum(not name_of(value) for value in names_of(payload.get("entities")))
            duplicate += sum(n - 1 for n in keys.values() if n > 1)
        return {"main_collection_exists": self.config.COLLECTION in self.collections,
                "invalid_vector_names": invalid, "duplicate_chunks": duplicate, **self.verify_sources()}


def check_api(side, config):
    from urllib.request import Request, urlopen

    expected = {
        "高血压有哪些症状": ("ok", ""),
        "高血压吃什么药": ("ok", ""),
        "偏头痛吃什么药": ("ok", "布洛芬"),
        "小腿抽筋吃什么药": ("ok", "拉伸"),
        "过敏吃什么药": ("clarify", ""),
        "过敏性鼻炎吃什么药": ("ok", "氯雷他定"),
        "芬必得厂家": ("ok", "中美天津史克制药有限公司"),
    }
    results = []
    for question, (status, term) in expected.items():
        try:
            req = Request(f"http://127.0.0.1:{config.APP_PORT}/ask",
                          data=json.dumps({"question": question}).encode(),
                          headers={"Content-Type": "application/json"})
            with urlopen(req, timeout=35) as response:
                answer = json.load(response)
            evidence = answer["evidence"]
            rows = answer.get("drug_summary") or []
            text = answer["answer"] + " " + " ".join(row["name"] for row in rows)
            refs = [int(ref) for ref in re.findall(r"\[(\d+)\]", answer["answer"])]
            if side == "a":
                refs.extend(row["reference"] for row in rows)
                cards = evidence.get("records") or []
                detail = {"graph_path": bool(evidence.get("cypher") and evidence.get("rows")),
                          "graph_rows": len(evidence.get("rows") or [])}
            else:
                cards, detail = evidence, {}
            citations = all(1 <= ref <= len(cards) for ref in refs)
            passed = answer["status"] == status and term in text and citations
            if question == "偏头痛吃什么药":
                passed &= bool(rows and refs and (side == "b" or detail["graph_path"]))
            if question == "小腿抽筋吃什么药":
                passed &= not rows and "碳酸钙" not in text and "葡萄糖酸钙" not in text
            results.append({"question": question, "status": answer["status"], "pass": bool(passed),
                            "evidence_cards": len(cards), "citations_in_range": citations, **detail})
        except Exception as exc:
            results.append({"question": question, "error": type(exc).__name__})
    return results


def worker(args):
    sys.path.insert(0, str(SIDES[args.only]))
    import config

    payload = json.loads(sys.stdin.read())
    if args.worker == "sources":
        from agent_sources import collect
        return collect(config, ROOT / "agent_sources.json", use_model=args.only == "b")
    if args.worker == "probe":
        return check_api(args.only, config)
    backend = (Graph if args.only == "a" else Vector)(args.only, config)
    if args.worker == "complete":
        return backend.complete(args.apply, payload)
    if args.worker == "dedupe":
        return backend.dedupe(args.apply)
    return getattr(backend, args.worker)()


def call_worker(side, phase, apply=False, payload=None):
    venv = SIDES[side] / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    python = str(venv) if venv.is_file() else sys.executable
    command = [python, str(Path(__file__).resolve()), "--only", side, "--worker", phase]
    if apply:
        command.append("--apply")
    result = subprocess.run(command, input=json.dumps(payload), encoding="utf-8",
                            capture_output=True, cwd=SIDES[side],
                            env={**os.environ, "PYTHONUTF8": "1"}, timeout=900)
    if result.returncode:
        raise RuntimeError(result.stdout.strip() or f"worker_exit_{result.returncode}")
    return json.loads(result.stdout)


def run(args):
    started = datetime.now(timezone.utc)
    sides = list(SIDES) if args.only == "both" else [args.only]
    report = {"generated_at": started.isoformat(), "mode": "apply" if args.apply else "dry-run",
              "inventory": {}, "dedupe": {}, "completion": {}, "verification": {}, "errors": []}

    def phase(side, name, **options):
        try:
            return call_worker(side, name, **options)
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            report["errors"].append({"side": side, "phase": name, "error": str(exc)})
            print(f"  {side.upper()} {name} 失败：{exc}", flush=True)
            return None

    print("阶段一  全局数据资产盘点", flush=True)
    for side in sides:
        if (inventory := phase(side, "inventory")) is not None:
            report["inventory"][side] = {"before": inventory}
            print(f"  {side.upper()} 疾病 {inventory['disease']} | 症状 {inventory['symptom']} | "
                  f"药品实体 {inventory['drug_entity']} | 药品名称 {inventory['drug_name']} | "
                  f"三元组 {inventory['triple']}", flush=True)
    ready = list(report["inventory"])
    print("阶段二  去重与实体合并", flush=True)
    for side in ready:
        report["dedupe"][side] = phase(side, "dedupe", apply=args.apply and args.apply_only in {side, "both"})
    print("阶段三  数据补全与关系修复", flush=True)
    applying = [side for side in ready if args.apply and args.apply_only in {side, "both"}]
    source_sync = phase("b" if "b" in applying else "a", "sources") if applying else {}
    if source_sync:
        report["source_sync"] = {key: value for key, value in source_sync.items() if key != "records"}
    for side in ready:
        if report["dedupe"][side] is not None:
            report["completion"][side] = phase(side, "complete", payload=(source_sync or {}).get("records", []),
                                               apply=args.apply and args.apply_only in {side, "both"})
    print("阶段四  一致性与问答抽检", flush=True)
    failed = False
    for side in ready:
        report["inventory"][side]["after"] = phase(side, "inventory")
        checks = phase(side, "verify") or {}
        questions = phase(side, "probe") or []
        report["verification"][side] = {**checks, "questions": questions}
        failed |= any(checks.get(name, 0) for name in (
            "duplicate_nodes", "parallel_edges", "invalid_names", "invalid_directions",
            "active_orphans", "invalid_vector_names", "duplicate_chunks", "source_integrity_errors"))
        failed |= checks.get("main_collection_exists") is False
        failed |= any(not result.get("pass") for result in questions)
    report["validation_passed"] = bool(ready) and not failed and not report["errors"]
    report["totals"] = {
        "nodes_deduplicated": sum((row or {}).get("nodes_merged", 0) for row in report["dedupe"].values()),
        "reverse_edges_corrected": sum((row or {}).get("reverse_fixed", 0) for row in report["completion"].values()),
        "attributes_completed": sum((row or {}).get("attrs_completed", 0) +
                                    (row or {}).get("verified_attributes_completed", 0)
                                    for row in report["completion"].values()),
    }
    report["duration_seconds"] = round((datetime.now(timezone.utc) - started).total_seconds(), 2)
    return report


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(report, handle, ensure_ascii=False, indent=2)
    temporary.replace(path)


@contextmanager
def run_lock():
    # 操作系统锁随进程退出释放，计划任务和手动触发不会同时改库。
    path = ROOT / "logs" / "agent_pipeline.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=("a", "b", "both"), default="both")
    parser.add_argument("--apply", action="store_true", help="将结果写入图谱和结构化库")
    parser.add_argument("--apply-only", choices=("a", "b", "both"), default="both")
    parser.add_argument("--daemon", action="store_true", help="按间隔持续运行")
    parser.add_argument("--interval-hours", type=float, default=24)
    parser.add_argument("--report", type=Path, default=ROOT / "audit_report.json")
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.worker:
        try:
            print(json.dumps(worker(args), ensure_ascii=False, default=str))
            return 0
        except Exception as exc:
            # 驱动异常可能携带连接串，审计仅记录异常类型。
            print(type(exc).__name__)
            return 1
    if args.interval_hours <= 0:
        parser.error("--interval-hours 必须大于零")
    while True:
        try:
            with run_lock():
                report = run(args)
                save_report(args.report, report)
        except PermissionError:
            print("流水线锁无法获取，请检查是否有另一个实例正在运行。", flush=True)
            if not args.daemon:
                return 1
            time.sleep(args.interval_hours * 3600)
            continue
        except Exception as exc:
            report = {"generated_at": datetime.now(timezone.utc).isoformat(), "validation_passed": False,
                      "errors": [{"error": type(exc).__name__}]}
            save_report(args.report, report)
        print(f"审计报告 {args.report} | 验证{'通过' if report['validation_passed'] else '有待处理'}", flush=True)
        if not args.daemon:
            return 0 if report["validation_passed"] else 1
        time.sleep(args.interval_hours * 3600)


if __name__ == "__main__":
    raise SystemExit(main())
