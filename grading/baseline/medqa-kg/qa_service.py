"""问答服务：预处理 → 实体识别 → 意图分类 → Cypher 查询 → 答案生成 + 四级降级。

六步 trace 与五段耗时全部随答案返回，evidence 保留 Cypher、参数与来源文档。
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import time
import uuid
from collections import defaultdict
from pathlib import Path

import torch

from config import (
    CLEAN_CORPUS, CONF_THRESHOLD, DICT_PATH, INTENT_CONF_TARGET, INTENT_MAX_LEN, INTENT_MODEL_PATH,
    INTENT_VOCAB_PATH, LOG_DIR, MODEL_PATH, TAG_PATH, TRIPLES_FILE, VOCAB_PATH,
)
from models import BiLSTMNER, TextCNN
from segment import load_words, segment

for name in ("preprocess", "ner", "cls", "query"):
    lg = logging.getLogger(name)
    if not lg.handlers:
        fh = logging.FileHandler(LOG_DIR / f"{name}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        lg.addHandler(fh)
        lg.setLevel(logging.INFO)

INTENT_LABELS = {
    "ask_drug": ("药品", "HAS_DRUG"),
    "ask_symptom": ("症状", "HAS_SYMPTOM"),
    "ask_check": ("检查", "NEED_CHECK"),
    "ask_prevent": ("预防措施", "PREVENTS"),
    "ask_complication": ("并发症", "HAS_COMPLICATION"),
    "ask_plan": ("治疗方案", None),
    "ask_cycle": ("治疗周期", None),
    "ask_interaction": ("药物相互作用", "INTERACTS_WITH"),
    "ask_disease": ("可能疾病", "HAS_SYMPTOM"),
}

RISK_PATTERNS = ["胸痛", "呼吸困难", "意识不清", "昏迷", "抽搐", "大出血", "自杀", "中毒", "窒息", "过量", "孕妇", "婴儿"]
RISK_ADVICE = "该问题涉及高风险情形，请立即前往急诊或拨打 120，不要仅依赖线上问答。孕妇、儿童用药必须由医生评估。"
CLARIFY_TEXT = "请补充具体的疾病名、药品名或症状，例如“高血压吃什么药”“布洛芬和氨氯地平能一起吃吗”。"
SAFETY_TEMPLATE = "【安全提示】{advice}\n\n以下为知识库可查信息，仅供参考：\n{body}"


def _now() -> float:
    return time.perf_counter()


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


class GraphBackend:
    """优先 Neo4j；数据库不可用时读取本地三元组快照，保证问答链路可演示。"""

    def __init__(self):
        self.driver = None
        self.local: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.props: dict[str, dict] = {}
        self.backend = "local"
        try:
            from neo4j import GraphDatabase
            from config import NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER
            self.driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
            self.driver.verify_connectivity()
            self.backend = "neo4j"
        except Exception:
            self.driver = None
        if self.driver is None:
            self._load_local()

    def _load_local(self) -> None:
        if not TRIPLES_FILE.exists():
            return
        with TRIPLES_FILE.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                t = json.loads(line)
                self.local[(t["relation"], t["source"])].append(t["target"])
        for key in self.local:
            self.local[key] = sorted(set(self.local[key]))

    def close(self):
        if self.driver:
            self.driver.close()

    def query(self, intent: str, name: str, name2: str | None = None) -> tuple[list[str], str, dict]:
        """返回 (结果列表, Cypher 文本, 参数)。Cypher 仅用于 evidence 展示。"""
        if intent == "ask_interaction":
            if name2:
                cypher = (
                    "MATCH (a:Drug {name: $drug_a})-[r:INTERACTS_WITH]-(b:Drug {name: $drug_b}) "
                    "RETURN r.desc AS desc"
                )
                params = {"drug_a": name, "drug_b": name2}
            else:
                cypher = (
                    "MATCH (a:Drug {name: $drug_a})-[r:INTERACTS_WITH]-(b:Drug) "
                    "RETURN b.name AS name, r.desc AS desc"
                )
                params = {"drug_a": name}
            if self.backend == "neo4j":
                with self.driver.session() as s:
                    rows = s.run(cypher, **params).data()
                return [r.get("desc") or r.get("name") for r in rows if r], cypher, params
            desc = ""
            for t in self.local.get(("INTERACTS_WITH", name), []):
                desc = desc or f"{name}与{t}存在相互作用"
            return ([desc] if desc else []), cypher, params

        relation = INTENT_LABELS.get(intent, (None, None))[1]
        params = {"name": name}
        if intent in ("ask_plan", "ask_cycle"):
            prop = "plan" if intent == "ask_plan" else "cycle"
            cypher = f"MATCH (d:Disease {{name: $name}}) RETURN d.{prop} AS value"
            if self.backend == "neo4j":
                with self.driver.session() as s:
                    rows = s.run(cypher, **params).data()
                return [r["value"] for r in rows if r.get("value")], cypher, params
            value = self.props.get(name, {}).get(prop, "")
            return ([value] if value else []), cypher, params

        if relation is None:
            return [], "", params
        if intent == "ask_disease":
            cypher = (
                "MATCH (d:Disease)-[:HAS_SYMPTOM]->(s:Symptom {name: $name}) "
                "RETURN d.name AS name LIMIT 10"
            )
            if self.backend == "neo4j":
                with self.driver.session() as s:
                    rows = s.run(cypher, **params).data()
                return [r["name"] for r in rows], cypher, params
            names = []
            for (rel, src), targets in self.local.items():
                if rel == "HAS_SYMPTOM" and name in targets:
                    names.append(src)
            return sorted(set(names))[:10], cypher, params

        cypher = f"MATCH (d:Disease {{name: $name}})-[:{relation}]->(n:{self._label_for(relation)}) RETURN n.name AS name LIMIT 10"
        if self.backend == "neo4j":
            with self.driver.session() as s:
                rows = s.run(cypher, **params).data()
            return [r["name"] for r in rows], cypher, params
        return self.local.get((relation, name), [])[:10], cypher, params

    @staticmethod
    def _label_for(relation: str) -> str:
        from schema import RELATIONS
        return RELATIONS[relation]["target"]

    def load_props(self) -> None:
        """本地模式补齐 plan/cycle 属性（来自 clean 快照）。"""
        if self.backend == "neo4j" or not CLEAN_CORPUS.exists():
            return
        with CLEAN_CORPUS.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                item = self.props.setdefault(rec.get("name", ""), {})
                for field in ("plan", "cycle", "desc"):
                    if not item.get(field) and rec.get(field):
                        item[field] = rec[field]


class QAEngine:
    def __init__(self):
        self.entity_dict = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
        self.entity_names = sorted(self.entity_dict.keys(), key=len, reverse=True)
        self.words = load_words()
        self.ner_model, self.vocab, self.id2tag = self._load_ner()
        self.intent_model, self.word2id, self.intent_labels = self._load_intent()
        self.backend = GraphBackend()
        self.backend.load_props()
        self.doc_index = self._build_doc_index()

    def _build_doc_index(self) -> dict[str, list[str]]:
        index: dict[str, list[str]] = defaultdict(list)
        if not CLEAN_CORPUS.exists():
            return index
        with CLEAN_CORPUS.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                name, doc_id = rec.get("name"), rec.get("doc_id")
                if name and doc_id and len(index[name]) < 3:
                    index[name].append(doc_id)
        return index

    def _load_ner(self):
        try:
            vocab = json.loads(VOCAB_PATH.read_text(encoding="utf-8"))
            tags = json.loads(TAG_PATH.read_text(encoding="utf-8"))
            model = BiLSTMNER(len(vocab) + 2, len(tags))
            model.load_state_dict(torch.load(MODEL_PATH, map_location="cpu"))
            model.eval()
            return model, vocab, {i: t for i, t in enumerate(tags)}
        except Exception:
            return None, {}, {}

    def _load_intent(self):
        try:
            data = json.loads(INTENT_VOCAB_PATH.read_text(encoding="utf-8"))
            word2id, labels = data["word2id"], data["labels"]
            model = TextCNN(len(word2id) + 2, len(labels))
            model.load_state_dict(torch.load(INTENT_MODEL_PATH, map_location="cpu"))
            model.eval()
            return model, word2id, {v: k for k, v in labels.items()}
        except Exception:
            return None, {}, {}

    def preprocess(self, question: str) -> str:
        text = (question or "").strip()
        text = text.replace("？", "?").replace("，", ",")
        text = re.sub(r"\s+", " ", text)
        text = text[:120]
        logging.getLogger("preprocess").info("q=%s len=%s", text, len(text))
        return text

    def recognize(self, text: str) -> tuple[list[dict], float]:
        """词典最长匹配优先，模型做补充，返回实体与置信度。"""
        hits = []
        i = 0
        while i < len(text):
            matched = None
            for name in self.entity_names:
                if text.startswith(name, i):
                    matched = name
                    break
            if matched:
                hits.append({"text": matched, "type": self.entity_dict[matched]["type"], "source": "dict"})
                i += len(matched)
            else:
                i += 1
        model_hits = []
        if self.ner_model is not None:
            ids = [self.vocab.get(ch, self.vocab.get("<unk>", 1)) for ch in text[:32]]
            if ids:
                with torch.no_grad():
                    logits = self.ner_model(torch.tensor([ids]))
                    pred = logits.argmax(-1)[0].tolist()
                    probs = torch.softmax(logits, dim=-1)[0].max(-1).values.tolist()
                cur = None
                for ch, tag_id, prob in zip(text[:32], pred, probs):
                    tag = self.id2tag.get(tag_id, "O")
                    if tag.startswith("B-"):
                        if cur:
                            model_hits.append(cur)
                        cur = {"text": ch, "type": tag[2:], "source": "model", "prob": prob}
                    elif tag.startswith("I-") and cur and tag[2:] == cur["type"]:
                        cur["text"] += ch
                        cur["prob"] = min(cur["prob"], prob)
                    else:
                        if cur:
                            model_hits.append(cur)
                        cur = None
                if cur:
                    model_hits.append(cur)
        merged = hits[:]
        for ent in model_hits:
            if ent["prob"] < 0.5 or len(ent["text"]) < 2:
                continue
            if not any(ent["text"] in h["text"] or h["text"] in ent["text"] for h in merged):
                merged.append({"text": ent["text"], "type": ent["type"], "source": "model"})
        merged.sort(key=lambda x: len(x["text"]), reverse=True)
        conf = 0.0
        if hits:
            conf = 0.98 if merged and merged[0]["source"] == "dict" else 0.9
        elif merged:
            conf = 0.6
        logging.getLogger("ner").info("hits=%s conf=%.2f", merged, conf)
        return merged, round(conf, 3)

    def classify(self, text: str, entities: list[dict]) -> tuple[str, float]:
        intent, conf = "clarify", 0.0
        if self.intent_model is not None:
            words = segment(text, self.words)[:INTENT_MAX_LEN] or ["<unk>"]
            ids = [self.word2id.get(w, self.word2id.get("<unk>", 1)) for w in words]
            pad = INTENT_MAX_LEN - len(ids)
            with torch.no_grad():
                logits = self.intent_model(torch.tensor([ids + [0] * pad]))
                prob = torch.softmax(logits, dim=-1)[0]
                idx = int(prob.argmax())
            intent, conf = self.intent_labels.get(idx, "clarify"), float(prob[idx])
        else:
            rules = {
                "ask_interaction": ["一起吃", "联用", "相互作用", "同服"],
                "ask_drug": ["吃什么药", "用什么药", "药物"],
                "ask_symptom": ["症状", "表现"],
                "ask_check": ["检查", "确诊"],
                "ask_prevent": ["预防"],
                "ask_complication": ["并发症"],
                "ask_plan": ["怎么治疗", "治疗方案"],
                "ask_cycle": ["多久", "周期"],
            }
            for key, words_ in rules.items():
                if any(w in text for w in words_):
                    intent, conf = key, 0.72
                    break
        # 双药实体 + 联用语气 → 强制相互作用意图
        drugs = [e for e in entities if e["type"] == "Drug"]
        if len(drugs) >= 2 and any(w in text for w in ("一起", "联用", "相互作用", "同服", "能同")):
            intent, conf = "ask_interaction", max(conf, 0.9)
        if intent == "clarify":
            conf = 0.0
        logging.getLogger("cls").info("intent=%s conf=%.3f", intent, conf)
        return intent, round(conf, 3)

    def _doc_ids(self, disease: str) -> list[str]:
        return list(self.doc_index.get(disease, []))[:3]

    def answer(self, question: str) -> dict:
        total_start = _now()
        t = _now()
        text = self.preprocess(question)
        preprocess_ms = _ms(t)

        t = _now()
        entities, ner_conf = self.recognize(text)
        ner_ms = _ms(t)

        t = _now()
        intent, intent_conf = self.classify(text, entities)
        cls_ms = _ms(t)

        entity = entities[0] if entities else None
        disease = next((e["text"] for e in entities if e["type"] == "Disease"), None)
        target = disease or (entity["text"] if entity else "")

        t = _now()
        cypher, params, rows = "", {}, []
        if intent not in ("clarify",) and target:
            second = entities[1]["text"] if len(entities) > 1 and entities[1]["type"] == "Drug" else None
            if intent == "ask_interaction":
                drugs = [e["text"] for e in entities if e["type"] == "Drug"]
                if drugs:
                    target = drugs[0]
                    second = drugs[1] if len(drugs) > 1 else None
            rows, cypher, params = self.backend.query(intent, target, second)
        query_ms = _ms(t)

        t = _now()
        status, answer = "ok", ""
        risk_hit = next((w for w in RISK_PATTERNS if w in text), None)

        if risk_hit:
            body = self._compose(intent, target, rows) if rows else "知识库暂未收录该条目的详细内容。"
            answer = SAFETY_TEMPLATE.format(advice=RISK_ADVICE, body=body)
            status = "safety"
        elif not any(e["source"] == "dict" for e in entities):
            # 只命中模型、没有词典实体时视为不可靠，要求澄清
            answer = CLARIFY_TEXT
            status = "clarify"
        elif rows:
            answer = self._compose(intent, target, rows)
        else:
            similar = difflib.get_close_matches(target, self.entity_names, n=3, cutoff=0.4)
            hint = f"你可能想问：{'、'.join(similar)}。" if similar else ""
            answer = f"知识库暂未收录“{target}”的{INTENT_LABELS.get(intent, ('相关信息',))[0]}。{hint}"
            status = "empty"
        answer += "\n\n（本回答基于教学知识图谱，仅供学习参考，不能替代医生诊断与处方。）"
        gen_ms = _ms(t)

        confidence = round(0.5 * ner_conf + 0.5 * intent_conf, 3)
        if status == "clarify" and confidence < CONF_THRESHOLD:
            confidence = min(confidence, 0.3)
        trace = [
            {"stage": "preprocess", "status": "ok", "detail": f"归一化后长度 {len(text)}"},
            {"stage": "ner", "status": "ok" if entities else "empty", "detail": entities, "confidence": ner_conf},
            {"stage": "intent", "status": "ok", "detail": intent, "confidence": intent_conf},
            {"stage": "parse", "status": "ok" if cypher else "skip", "detail": {"cypher": cypher, "params": params}},
            {"stage": "query", "status": "ok" if rows else "empty", "detail": f"{len(rows)} 条结果"},
            {"stage": "answer", "status": status, "detail": f"置信度 {confidence}"},
        ]
        logging.getLogger("query").info("intent=%s entity=%s rows=%s status=%s cypher=%s",
                                        intent, target, len(rows), status, cypher)
        result = {
            "question_id": uuid.uuid4().hex[:12],
            "question": text,
            "answer": answer,
            "status": status,
            "intent": intent,
            "entity": target,
            "entities": entities,
            "confidence": confidence,
            "confidence_detail": {"ner": ner_conf, "intent": intent_conf},
            "evidence": {
                "backend": self.backend.backend,
                "cypher": cypher,
                "params": params,
                "rows": rows,
                "doc_ids": self._doc_ids(target),
                "sources": ["临床诊疗指南（教学模拟版）", "药品说明书（教学模拟版）"],
            },
            "timings": {
                "preprocess_ms": preprocess_ms, "ner_ms": ner_ms, "intent_ms": cls_ms,
                "query_ms": query_ms, "answer_ms": gen_ms, "model_ms": round(ner_ms + cls_ms, 2),
                "total_ms": _ms(total_start),
            },
            "trace": trace,
        }
        return result

    def _compose(self, intent: str, target: str, rows: list[str]) -> str:
        if intent == "ask_interaction":
            return f"{target}的相互作用提示：{'；'.join(rows[:3])}。"
        if intent == "ask_plan":
            return f"{target}的治疗方案：{rows[0]}"
        if intent == "ask_cycle":
            return f"{target}的治疗周期：{rows[0]}"
        label = INTENT_LABELS.get(intent, ("相关信息",))[0]
        return f"{target}的{label}：{'、'.join(rows[:8])}。"

    def health(self) -> dict:
        return {
            "neo4j": self.backend.backend == "neo4j",
            "graph_backend": self.backend.backend,
            "dict_entities": len(self.entity_names),
            "ner_model": self.ner_model is not None,
            "intent_model": self.intent_model is not None,
            "threshold": CONF_THRESHOLD,
            "intent_target": INTENT_CONF_TARGET,
        }


if __name__ == "__main__":
    import sys
    engine = QAEngine()
    print(json.dumps(engine.answer(sys.argv[1] if len(sys.argv) > 1 else "高血压吃什么药"),
                     ensure_ascii=False, indent=2))
