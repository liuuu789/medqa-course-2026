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
    CLEAN_CORPUS, CONF_THRESHOLD, DICT_PATH, DRUG_ALIAS_PATH, INTENT_CONF_TARGET, INTENT_MAX_LEN,
    INTENT_MODEL_PATH, INTENT_VOCAB_PATH, INTERACTION_RULES_PATH, LOG_DIR, MODEL_PATH, RAW_CORPUS,
    TAG_PATH, TERM_ALIAS_PATH, TRIPLES_FILE, VOCAB_PATH,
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
    "ask_usage": ("用法用量", None),
}

RISK_PATTERNS = ["胸痛", "呼吸困难", "意识不清", "昏迷", "抽搐", "大出血", "自杀", "中毒", "窒息", "过量", "孕妇", "婴儿", "怀孕", "哺乳", "儿童", "婴幼儿", "误服", "超量", "停药", "肝肾功能不全", "自伤"]
OUT_OF_SCOPE = ["火星", "外星", "非人类", "宠物", "股票", "彩票", "编程", "天气预报"]
RISK_ADVICE = "该问题涉及高风险情形，请立即前往急诊或拨打 120，不要仅依赖线上问答。孕妇、儿童用药必须由医生评估。"
CLARIFY_TEXT = "请补充具体的疾病名、药品名或症状，例如“高血压吃什么药”“布洛芬和氨氯地平能一起吃吗”。"
SAFETY_TEMPLATE = "【安全提示】{advice}\n\n以下为知识库可查信息，仅供参考：\n{body}"


def _now() -> float:
    return time.perf_counter()


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 2)


_CORE_NOISE = re.compile(
    r"(吃什么药|用什么药|怎么治疗|怎么治|怎么办|如何治疗|如何|是什么病|是什么|有什么症状|"
    r"有哪些症状|症状|治疗|预防|需要|可以|应该|的|吗|呢|啊|呀|？|\?|，|,|。)")


def _core_keyword(text: str) -> str:
    """从自然问句里截核心词，供全图 CONTAINS 模糊查询。"""
    return _CORE_NOISE.sub("", str(text or "")).strip()[:12]


_KB_METRICS: dict = {"ts": 0.0, "data": {}}


def _count_lines(path) -> int:
    """统计 JSONL 行数；文件缺失或读取失败按 0 处理，不影响健康检查。"""
    try:
        with path.open(encoding="utf-8") as fp:
            return sum(1 for _ in fp)
    except Exception:
        return 0


class GraphBackend:
    """优先 Neo4j；数据库不可用时读取本地三元组快照，保证问答链路可演示。"""

    def __init__(self):
        self.driver = None
        self.local: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.drug_diseases: dict[str, list[str]] = defaultdict(list)
        self.props: dict[str, dict] = {}
        self.backend = "local"
        self.last_scope = "teaching"
        self._last_try = 0.0
        if not self._ensure_neo4j(min_interval=0):
            self._load_local()

    def _ensure_neo4j(self, min_interval: float = 10.0) -> bool:
        """Neo4j 可能比 api 晚就绪，降级后按间隔重连，避免一次失败就永久降级。"""
        if self.backend == "neo4j" and self.driver is not None:
            return True
        now = time.time()
        if now - self._last_try < min_interval:
            return False
        self._last_try = now
        try:
            from neo4j import GraphDatabase
            from config import NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER
            driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD), connection_timeout=5)
            driver.verify_connectivity()
            self.driver = driver
            self.backend = "neo4j"
            return True
        except Exception:
            self.driver = None
            return False

    def fuzzy(self, keyword: str, limit: int = 5) -> list[dict]:
        """全图模糊匹配：词典/NER 漏识别时兜底，返回可能想找的疾病/药品节点。"""
        keyword = str(keyword or "").strip()
        if len(keyword) < 2:
            return []
        if self._ensure_neo4j():
            for kw in (keyword, keyword[:-1] if len(keyword) > 2 else ""):
                if not kw:
                    continue
                with self.driver.session() as s:
                    rows = s.run(
                        "MATCH (n) WHERE (n:Disease OR n:Symptom OR n:Drug) "
                        "AND n.name CONTAINS $kw "
                        "RETURN DISTINCT n.name AS name, labels(n)[0] AS label "
                        "ORDER BY size(n.name) LIMIT $limit",
                        kw=kw, limit=limit).data()
                if rows:
                    hits = [{"name": row["name"], "type": row["label"]} for row in rows]
                    hits = [hit for hit in hits if hit["name"] != keyword]
                    if hits:
                        return hits
            return []
        names = [name for name in self.props if keyword in name][:limit]
        return [{"name": name, "type": ""} for name in names]

    def _load_local(self) -> None:
        if not TRIPLES_FILE.exists():
            return
        with TRIPLES_FILE.open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                t = json.loads(line)
                self.local[(t["relation"], t["source"])].append(t["target"])
                if t["relation"] == "HAS_DRUG":
                    self.drug_diseases[t["target"]].append(t["source"])
        for key in self.local:
            self.local[key] = sorted(set(self.local[key]))
        for drug in self.drug_diseases:
            self.drug_diseases[drug] = sorted(set(self.drug_diseases[drug]))

    def close(self):
        if self.driver:
            self.driver.close()

    def query(self, intent: str, name: str, name2: str | None = None, entity_type: str = "Disease") -> tuple[list[str], str, dict]:
        """返回实际执行的查询、参数与结果；权威图谱无结果时回落到教学图谱。"""
        self._ensure_neo4j()
        from config import KB_USE_AUTHORITY
        if entity_type == "Drug":
            # 药品为主语：反向查询该药出现在哪些疾病的治疗方案中
            return self._query_drug(intent, name)
        if KB_USE_AUTHORITY:
            from kb.authority import query_graph
            rows, cypher, params = query_graph(self, intent, name)
            if rows:
                self.last_scope = "authoritative"
                return rows, cypher, params
            teach_rows, teach_cypher, teach_params = self._query_teaching(intent, name, name2)
            if teach_rows:
                self.last_scope = "teaching"
                return teach_rows, teach_cypher, teach_params
            self.last_scope = "authoritative"
            return rows, cypher, params
        self.last_scope = "teaching"
        return self._query_teaching(intent, name, name2)

    def _query_drug(self, intent: str, name: str) -> tuple[list[str], str, dict]:
        """药品为主语：先查权威图谱的药品—疾病关系，再回落到教学图谱。"""
        self.last_scope = "teaching"
        params = {"name": name}
        if intent not in ("ask_drug", "ask_usage", "ask_plan"):
            return [], "", params
        from config import KB_USE_AUTHORITY
        if KB_USE_AUTHORITY:
            from kb.authority import query_drug_graph
            auth_rows, auth_cypher, auth_params = query_drug_graph(self, name)
            if auth_rows:
                self.last_scope = "authoritative"
                return auth_rows, auth_cypher, auth_params
        cypher = ("MATCH (d:Disease)-[:HAS_DRUG]->(x:Drug {name: $name}) "
                  "RETURN d.name AS name ORDER BY d.name LIMIT 60")
        if self.backend == "neo4j":
            with self.driver.session() as s:
                rows = s.run(cypher, **params).data()
            return [r["name"] for r in rows], cypher, params
        return self.drug_diseases.get(name, [])[:60], cypher, params

    def _query_teaching(self, intent: str, name: str, name2: str | None = None) -> tuple[list[str], str, dict]:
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
                "RETURN d.name AS name ORDER BY d.name LIMIT 60"
            )
            if self.backend == "neo4j":
                with self.driver.session() as s:
                    rows = s.run(cypher, **params).data()
                return [r["name"] for r in rows], cypher, params
            names = []
            for (rel, src), targets in self.local.items():
                if rel == "HAS_SYMPTOM" and name in targets:
                    names.append(src)
            return sorted(set(names))[:60], cypher, params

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
        from config import RUNTIME_TORCH_THREADS
        torch.set_num_threads(RUNTIME_TORCH_THREADS)
        self.entity_dict = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
        self.entity_names = sorted(self.entity_dict.keys(), key=len, reverse=True)
        self.alias = self._load_alias()
        self.alias_names = sorted(self.alias.keys(), key=len, reverse=True)
        self.interaction_rules = self._load_rules(self.entity_dict)
        self._dict_stamp = DICT_PATH.stat().st_mtime_ns if DICT_PATH.exists() else 0
        self.words = load_words()
        self.ner_model, self.vocab, self.id2tag = self._load_ner()
        self.intent_model, self.word2id, self.intent_labels = self._load_intent()
        self.backend = GraphBackend()
        self.backend.load_props()
        self.doc_index = self._build_doc_index()

    def _load_alias(self) -> dict:
        """商品名/口语名 → 词典规范名，只保留规范名真实存在的条目。"""
        merged: dict[str, str] = {}
        for path in (DRUG_ALIAS_PATH, TERM_ALIAS_PATH):
            if not path.exists():
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            merged.update({k: v for k, v in raw.items() if v in self.entity_dict})
        return merged

    @staticmethod
    def _load_rules(entity_dict: dict) -> dict:
        """加载人工整理的相互作用表，只保留两药都在词典里的条目。"""
        if not INTERACTION_RULES_PATH.exists():
            return {}
        raw = json.loads(INTERACTION_RULES_PATH.read_text(encoding="utf-8"))
        rules = {}
        for rule in raw.get("rules", []):
            drugs = rule.get("drugs") or []
            if len(drugs) != 2 or not all(
                    d in entity_dict and entity_dict[d].get("type") == "Drug" for d in drugs):
                continue
            rules["|".join(sorted(drugs))] = rule
        return rules

    def _interaction_rule(self, drug_a: str, drug_b: str) -> dict | None:
        return self.interaction_rules.get("|".join(sorted((drug_a, drug_b))))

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
        logging.getLogger("preprocess").info("q_len=%s", len(text))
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
                # 商品名/别名（如芬必得→布洛芬）映射到词典通用名
                alias_hit = next((a for a in self.alias_names if text.startswith(a, i)), None)
                if alias_hit:
                    canonical = self.alias[alias_hit]
                    hits.append({"text": canonical, "type": self.entity_dict[canonical]["type"],
                                 "source": "dict", "alias": alias_hit})
                    i += len(alias_hit)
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
            # 商品名已由别名表映射成通用名，模型对同一片段的重复识别直接丢弃
            if ent["text"] in self.alias:
                continue
            if not any(ent["text"] in h["text"] or h["text"] in ent["text"]
                       or ent["text"] in (h.get("alias") or "") or (h.get("alias") or "") in ent["text"]
                       for h in merged):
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
                "ask_prevent": ["预防", "怎么办", "怎么处理", "如何处理", "急救", "怎么护理"],
                "ask_complication": ["并发症"],
                "ask_plan": ["怎么治疗", "治疗方案"],
                "ask_cycle": ["多久", "周期"],
            }
            for key, words_ in rules.items():
                if any(w in text for w in words_):
                    intent, conf = key, 0.72
                    break
        # 关键词兜底：模型对“怎么吃/有什么作用”一类问句容易误判成“检查”
        if any(w in text for w in ("怎么吃", "怎么用", "怎么服用", "怎么喝", "用法", "用量", "吃几次",
                                   "一次吃", "吃多少", "服用方法", "饭前", "饭后")):
            intent, conf = "ask_usage", max(conf, 0.85)
        elif any(w in text for w in ("有什么作用", "有什么用", "干什么用", "用来治", "治什么", "适应症")):
            intent, conf = "ask_drug", max(conf, 0.85)
        elif any(w in text for w in ("怎么诊断", "如何诊断", "怎么确诊", "如何确诊", "做什么检查", "哪些检查")):
            intent, conf = "ask_check", max(conf, 0.85)
        # “怎么办/怎么处理”这类问法：词典和模型常判成治疗方案，而新补语料没有 plan 字段，
        # 统一按预防/处理建议回答，避免答空
        if any(w in text for w in ("怎么办", "怎么处理", "如何处理", "急救", "怎么护理")) \
                and intent in ("ask_plan", "clarify", "ask_cycle"):
            intent, conf = "ask_prevent", max(conf, 0.8)
        # 有词典实体但模型判歧义时，用问句关键词兜底，避免“感冒有什么症状”被要求澄清
        if intent == "clarify" and any(e["source"] == "dict" for e in entities):
            if any(w in text for w in ("症状", "表现")):
                intent, conf = "ask_symptom", 0.8
            elif any(w in text for w in ("吃什么", "吃什么药", "用什么药", "用什么", "药物")):
                intent, conf = "ask_drug", 0.8
            elif any(w in text for w in ("怎么治", "治疗", "怎么办", "怎么处理", "如何处理", "急救", "怎么护理")):
                intent, conf = "ask_prevent", 0.8
            elif any(w in text for w in ("多久", "周期")):
                intent, conf = "ask_cycle", 0.8
        # 双药实体 + 联用语气 → 强制相互作用意图
        drugs = [e for e in entities if e["type"] == "Drug"]
        if len(drugs) >= 2 and any(w in text for w in ("一起", "联用", "相互作用", "同服", "能同")):
            intent, conf = "ask_interaction", max(conf, 0.9)
        # 只输入药名（含商品名）时按“问药”处理，避免被判成症状/相互作用导致查空
        core = re.sub(r"[\s，,。？?！!、]", "", text)
        drug_names = {e["text"] for e in drugs}
        bare_drug = core in drug_names or self.alias.get(core) in drug_names
        if drugs and bare_drug and intent not in ("ask_drug", "ask_usage"):
            intent, conf = "ask_drug", max(conf, 0.8)
        elif len(drugs) == 1 and intent == "ask_interaction":
            intent, conf = "ask_drug", max(conf, 0.8)
        if intent == "clarify":
            conf = 0.0
        logging.getLogger("cls").info("intent=%s conf=%.3f", intent, conf)
        return intent, round(conf, 3)

    def _doc_ids(self, disease: str) -> list[str]:
        return list(self.doc_index.get(disease, []))[:3]

    def answer(self, question: str) -> dict:
        stamp = DICT_PATH.stat().st_mtime_ns if DICT_PATH.exists() else 0
        if stamp != getattr(self, "_dict_stamp", 0):
            self.entity_dict = json.loads(DICT_PATH.read_text(encoding="utf-8"))
            self.entity_names = sorted(self.entity_dict, key=len, reverse=True)
            self.alias = self._load_alias()
            self.alias_names = sorted(self.alias.keys(), key=len, reverse=True)
            self.interaction_rules = self._load_rules(self.entity_dict)
            self.words = load_words()
            self.doc_index = self._build_doc_index()
            if self.backend.backend == "local":
                self.backend.local.clear()
                self.backend.props.clear()
                self.backend._load_local()
                self.backend.load_props()
            self._dict_stamp = stamp
        total_start = _now()
        t = _now()
        text = self.preprocess(question)
        preprocess_ms = _ms(t)
        if any(word in text for word in RISK_PATTERNS):
            return {
                "question_id": uuid.uuid4().hex[:12], "question": text,
                "status": "safety", "answer": "【安全提示】" + RISK_ADVICE
                    + "\n本问题不提供具体用药建议。仅供参考，不能替代医生诊断与处方。",
                "intent": "safety", "entity": "", "entities": [], "confidence": 1.0,
                "confidence_detail": {"ner": 0.0, "intent": 0.0},
                "evidence": {"backend": self.backend.backend, "cypher": "", "params": {},
                             "rows": [], "doc_ids": [], "sources": []},
                "timings": {"preprocess_ms": preprocess_ms, "ner_ms": 0.0, "intent_ms": 0.0,
                            "query_ms": 0.0, "answer_ms": 0.0, "model_ms": 0.0, "total_ms": _ms(total_start)},
                "trace": [{"stage": stage, "status": "safety" if stage == "answer" else "skip",
                           "detail": "高风险提前拦截"} for stage in
                          ("preprocess", "ner", "intent", "parse", "query", "answer")],
            }

        t = _now()
        entities, ner_conf = self.recognize(text)
        ner_ms = _ms(t)

        t = _now()
        intent, intent_conf = self.classify(text, entities)
        cls_ms = _ms(t)

        entity = entities[0] if entities else None
        disease = next((e["text"] for e in entities if e["type"] == "Disease" and e["source"] == "dict"), None) \
            or next((e["text"] for e in entities if e["type"] == "Disease"), None)
        target = disease or (entity["text"] if entity else "")

        t = _now()
        cypher, params, rows = "", {}, []
        target_type = next((e["type"] for e in entities if e["text"] == target), "")
        if intent not in ("clarify",) and target:
            second = entities[1]["text"] if len(entities) > 1 and entities[1]["type"] == "Drug" else None
            if intent == "ask_interaction":
                drugs = [e["text"] for e in entities if e["type"] == "Drug"]
                if drugs:
                    target = drugs[0]
                    target_type = "Drug"
                    second = drugs[1] if len(drugs) > 1 else None
            rows, cypher, params = self.backend.query(intent, target, second,
                                                     entity_type=target_type or "Disease")
            # 症状词同时建了疾病节点：原意图查不到时再退回“可能疾病”，避免“发烧怎么办”答空
            if (not rows and target_type == "Symptom"
                    and intent in ("ask_plan", "ask_drug", "ask_check", "ask_symptom")):
                intent, intent_conf = "ask_disease", max(intent_conf, 0.8)
                rows, cypher, params = self.backend.query(intent, target, second,
                                                          entity_type=target_type)
        query_ms = _ms(t)

        t = _now()
        status, answer = "ok", ""
        rule_used = None
        risk_hit = next((w for w in RISK_PATTERNS if w in text), None)

        if risk_hit:
            body = "本问题不提供具体用药建议，请由医生评估。"
            answer = SAFETY_TEMPLATE.format(advice=RISK_ADVICE, body=body)
            status = "safety"
        elif any(w in text for w in OUT_OF_SCOPE):
            answer = "知识库仅覆盖人类医药资料，未收录该问题所需的证据。"
            status = "empty"
        elif not any(e["source"] == "dict" for e in entities):
            # 词典/NER 都没识别到：先做全图模糊查询，能命中就给“您是否想找”
            fuzzy_hits = self.backend.fuzzy(target or _core_keyword(text))
            if fuzzy_hits:
                names = "、".join(hit["name"] for hit in fuzzy_hits[:3])
                answer = f"您是否想找：{names}？"
                rows = [hit["name"] for hit in fuzzy_hits]
                cypher, params = "MATCH (n) WHERE n.name CONTAINS $keyword RETURN n LIMIT 5", {
                    "keyword": target or _core_keyword(text)}
                status = "ok"
            else:
                answer = CLARIFY_TEXT
                status = "clarify"
        elif rows:
            answer = self._compose(intent, target, rows, target_type)
            # 用户输入商品名时，先把“商品名→通用名”说清楚
            alias_used = next((e.get("alias") for e in entities if e.get("alias")), None)
            if alias_used and target_type == "Drug":
                answer = f"“{alias_used}”的通用名是{target}（同一成分的商品名可能不止一个）。\n" + answer
            # 权威资料几乎只给药物类别时，附教学图谱里的具体药品（含商品名），并明确标注来源
            if self.backend.last_scope == "authoritative" and intent == "ask_drug" and (target_type or "Disease") == "Disease":
                teach_rows, _, _ = self.backend._query_teaching(intent, target, second)
                concrete = [row for row in rows if not self._is_drug_class(row)]
                extra = [r for r in teach_rows
                         if r not in rows and not self._is_drug_class(r)][:6]
                # 权威行里具体药名不足两个（如偏头痛仅“舒马曲坦”），用教学图谱补足
                if extra and len(concrete) < 2:
                    answer += ("\n教学图谱补充的具体药品：" + "、".join(x + self._brand_note(x) for x in extra)
                               + "（教学模拟语料，仅供学习参考）。")
        elif intent == "ask_interaction" and len([e for e in entities if e["type"] == "Drug"]) >= 2:
            # 图谱没有直接联用边时，先查人工整理的相互作用表，再退回两药各自适应范围
            drugs = [e["text"] for e in entities if e["type"] == "Drug"][:2]
            rule_used = self._interaction_rule(drugs[0], drugs[1])
            if rule_used:
                answer = self._compose_rule(drugs[0], drugs[1], rule_used)
            else:
                answer = self._interaction_fallback(entities)
            status = "ok"
        else:
            # 药品类问句（如治疗周期）缺失时保持 empty，不把同类别药当成“想找的疾病”
            is_drug_query = any(e.get("type") == "Drug" for e in entities)
            if not is_drug_query and self.alias.get(target):
                # 口语词（流鼻涕/拉肚子）优先回到规范病名，而不是随便 CONTAINS 到“鼻塞”
                fuzzy_hits = [{"name": self.alias[target], "type": "Disease"}]
            else:
                fuzzy_hits = [] if is_drug_query else self.backend.fuzzy(
                    target or _core_keyword(text))
            if fuzzy_hits:
                first = fuzzy_hits[0]["name"]
                rows2, cypher2, params2 = self.backend.query(
                    intent, first, second, entity_type=fuzzy_hits[0]["type"] or "Disease")
                if not rows2 and intent in ("ask_plan", "ask_check", "ask_symptom"):
                    # 新注入疾病没有 plan/check 属性时，退到常用药，避免只给一句“想找”
                    rows2, cypher2, params2 = self.backend.query(
                        "ask_drug", first, second, entity_type="Disease")
                names = "、".join(hit["name"] for hit in fuzzy_hits[:3])
                if rows2:
                    answer = (self._compose(intent, first, rows2, fuzzy_hits[0]["type"] or "Disease")
                              + f"\n\n您是否想找：{names}？")
                    rows, cypher, params = rows2, cypher2, params2
                else:
                    answer = f"您是否想找：{names}？\n图谱已收录这些相关节点，换个更具体的问法即可查看。"
                status = "ok"
            else:
                similar = difflib.get_close_matches(target, self.entity_names, n=3, cutoff=0.4)
                hint = f"你可能想问：{'、'.join(similar)}。" if similar else ""
                answer = f"知识库暂未收录“{target}”的{INTENT_LABELS.get(intent, ('相关信息',))[0]}。{hint}"
                status = "empty"
        scope = self.backend.last_scope
        note = ("（本回答基于教学知识图谱，仅供学习参考，不能替代医生诊断与处方。）"
                if scope == "teaching" else "（本回答仅依据已登记的权威资料：WHO / 国家卫健委 / 中国疾控中心，仅供参考。）")
        answer += "\n\n" + note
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
                "sources": ([f"人工整理药理学提示（教学示例）：{'×'.join(rule_used['drugs'])}"]
                            if rule_used else
                            ["教学模拟语料：由 corpus_gen.py 基于疾病/症状/药品/检查种子词典模板合成，非真实指南或说明书"]),
            },
            "timings": {
                "preprocess_ms": preprocess_ms, "ner_ms": ner_ms, "intent_ms": cls_ms,
                "query_ms": query_ms, "answer_ms": gen_ms, "model_ms": round(ner_ms + cls_ms, 2),
                "total_ms": _ms(total_start),
            },
            "trace": trace,
        }
        result["source_mode"] = scope
        if scope == "authoritative":
            from kb.authority import evidence_for, evidence_for_drug
            if rows and target_type == "Drug":
                sources = evidence_for_drug(target)
            else:
                sources = evidence_for(intent, target) if rows else []
            result["evidence"]["records"] = sources
            result["evidence"]["doc_ids"] = [source["doc_id"] for source in sources]
            result["evidence"]["sources"] = [source["source"] + "：" + source["url"] for source in sources]
        else:
            result["evidence"]["records"] = []
        return result

    NSAID_DRUGS = {"布洛芬", "阿司匹林", "双氯芬酸钠", "吲哚美辛", "萘普生"}
    PREGNANCY_MARKERS = ("妊娠", "先兆流产", "产后", "哺乳")

    def _rank_drug_diseases(self, drug: str, rows: list[str]) -> list[str]:
        """按科室相关性排序，并剔除 NSAID 与妊娠相关疾病这类明显矛盾的教学关系。"""
        dept = (self.entity_dict.get(drug) or {}).get("dept")
        blocked = drug in self.NSAID_DRUGS
        graded = []
        for name in rows:
            if blocked and any(mark in name for mark in self.PREGNANCY_MARKERS):
                continue
            other = (self.entity_dict.get(name) or {}).get("dept")
            graded.append((0 if dept and other == dept else 1, name))
        graded.sort(key=lambda item: (item[0], item[1]))
        return [name for _, name in graded]

    def _rank_symptom_diseases(self, symptom: str, rows: list[str]) -> list[str]:
        """症状→疾病按科室相关性排序，同科室优先，避免“腹泻”列出跨科室疾病。"""
        dept = (self.entity_dict.get(symptom) or {}).get("dept")
        graded = []
        for name in rows:
            other = (self.entity_dict.get(name) or {}).get("dept")
            graded.append((0 if dept and other == dept else 1, name))
        graded.sort(key=lambda item: (item[0], item[1]))
        return [name for _, name in graded]

    @staticmethod
    def _is_drug_class(name: str) -> bool:
        """区分“镇痛药/抗偏头痛药物”这类药物类别与“布洛芬/舒马曲坦”这类具体药名。"""
        return name.endswith(("药物", "药", "剂", "类", "治疗", "方案"))

    def _brand_note(self, drug: str) -> str:
        """把商品名（如中美史克芬必得）标注到通用名后面，商品名本身不单独建节点。"""
        meta = self.entity_dict.get(drug)
        if not isinstance(meta, dict) or meta.get("type") != "Drug":
            return ""
        brands = sorted((a for a, c in self.alias.items() if c == drug and a != drug), key=len, reverse=True)
        return f"（商品名：{'、'.join(brands[:2])}）" if brands else ""

    def _compose(self, intent: str, target: str, rows: list[str], entity_type: str = "Disease") -> str:
        if intent == "ask_interaction":
            return f"{target}的相互作用提示：{'；'.join(rows[:3])}。"
        if entity_type == "Symptom" and intent == "ask_disease":
            listed = "、".join(self._rank_symptom_diseases(target, rows)[:8])
            return (f"{target}的可能疾病：{listed}。同一症状可能对应多种疾病，"
                    "以上仅为教学图谱检索结果，不能作为自我诊断依据。")
        if entity_type == "Drug":
            listed = "、".join(self._rank_drug_diseases(target, rows)[:6])
            if self.backend.last_scope == "authoritative":
                return (f"{target}{self._brand_note(target)}在已核对的权威资料中被列为：{listed}的治疗用药。"
                        "具体适应症、剂量与禁忌须以药品说明书和医生意见为准。")
            if intent == "ask_usage":
                return (f"{target}{self._brand_note(target)}的具体用法用量请以药品说明书为准；"
                        f"教学图谱中它出现在以下疾病的用药方案：{listed}。")
            return (f"{target}{self._brand_note(target)}在教学图谱中出现在以下疾病的用药方案：{listed}。"
                    "教学图谱由模板合成、未经核对，这不代表它可以自行用于这些疾病，"
                    "具体用法用量请遵医嘱或按药品说明书。")
        if intent == "ask_plan":
            if self.backend.last_scope == "authoritative":
                listed = "、".join(name + self._brand_note(name) for name in rows[:6])
                return (f"{target}的治疗用药（权威资料摘编）：{listed}。"
                        "完整方案（含剂量、疗程与联合用药）须由医生制定。")
            return f"{target}的治疗方案：{rows[0]}"
        if intent == "ask_cycle":
            return f"{target}的治疗周期：{rows[0]}"
        label = INTENT_LABELS.get(intent, ("相关信息",))[0]
        listed = "、".join(name + self._brand_note(name) for name in rows[:8])
        return f"{target}的{label}：{listed}。"

    @staticmethod
    def _compose_rule(drug_a: str, drug_b: str, rule: dict) -> str:
        level = {"avoid": "不建议自行合用", "caution": "需谨慎", "monitor": "需在医生监测下使用"}.get(
            rule.get("level", ""), "需谨慎")
        return (f"【药物相互作用·教学整理】{drug_a} 与 {drug_b}（{level}）：{rule.get('text', '')}"
                f"{rule.get('advice', '')}\n"
                "来源：人工整理的药理学提示（教学示例），不可作为处方依据。")

    def _interaction_fallback(self, entities: list[dict]) -> str:
        """无直接联用边时的降级答案：给出两种药各自的适应范围，并明确不具备联用结论。"""
        scope = self.backend.last_scope  # 联用结论本身不来自权威资料，避免污染来源标注
        drugs = [e["text"] for e in entities if e["type"] == "Drug"][:2]
        if len(drugs) < 2:
            return f"知识库暂未收录“{drugs[0] if drugs else ''}”的相关信息。"
        parts = []
        for drug in drugs:
            related, _, _ = self.backend._query_drug("ask_drug", drug)
            related = self._rank_drug_diseases(drug, related)
            parts.append(f"{drug}见于：{'、'.join(related[:5])}。" if related else f"{drug}暂未收录相关疾病。")
        self.backend.last_scope = scope
        return (f"知识图谱中暂未收录“{drugs[0]}”与“{drugs[1]}”的直接相互作用记录。"
                + "".join(parts)
                + "两者能否同服必须由医生或药师评估，请勿自行合用；"
                "可查阅药品说明书【药物相互作用】项或咨询药师。")

    def kb_audit(self) -> dict:
        """药名与药理关系体检：别名完整性、孤儿药、妊娠矛盾关系、相互作用规则。"""
        drugs = {k for k, v in self.entity_dict.items() if v.get("type") == "Drug"}
        covered, contradictions = set(), set()
        if CLEAN_CORPUS.exists():
            with CLEAN_CORPUS.open(encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    name = rec.get("name", "")
                    for drug in rec.get("drug") or []:
                        if drug in drugs:
                            covered.add(drug)
                        if drug in self.NSAID_DRUGS and any(m in name for m in self.PREGNANCY_MARKERS):
                            contradictions.add(f"{drug}→{name}")
        return {
            "dict_entities": len(self.entity_dict), "drugs": len(drugs),
            "alias_total": len(self.alias),
            "alias_missing_target": sorted({v for v in self.alias.values() if v not in self.entity_dict}),
            "orphan_drugs": sorted(drugs - covered),
            "pregnancy_contradictions": sorted(contradictions),
            "curated_interaction_rules": len(self.interaction_rules),
        }

    def _corpus_metrics(self) -> dict:
        """语料/三元组/图规模，60 秒缓存，避免每次 /health 都扫文件与查图。"""
        now = time.time()
        if _KB_METRICS["data"] and now - _KB_METRICS["ts"] < 60:
            return _KB_METRICS["data"]
        data = {"raw_docs": _count_lines(RAW_CORPUS), "clean_docs": _count_lines(CLEAN_CORPUS),
                "triples": _count_lines(TRIPLES_FILE), "graph_nodes": 0, "graph_edges": 0}
        if self.backend.backend == "neo4j" and self.backend.driver is not None:
            try:
                with self.backend.driver.session() as session:
                    data["graph_nodes"] = session.run("MATCH (n) RETURN count(n) AS c").single()["c"]
                    data["graph_edges"] = session.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
            except Exception:
                logger.warning("graph count failed", exc_info=True)
        _KB_METRICS.update(ts=now, data=data)
        return data

    def health(self) -> dict:
        self.backend._ensure_neo4j()
        return {
            "neo4j": self.backend.backend == "neo4j",
            "graph_backend": self.backend.backend,
            **self._corpus_metrics(),
            "dict_entities": len(self.entity_names),
            "aliases": len(self.alias),
            "interaction_rules": len(self.interaction_rules),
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
