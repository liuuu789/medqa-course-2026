"""RAG 主链路：脱敏 → 实体 → 向量检索 → 在线生成 → 五段耗时与状态机。"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from pathlib import Path

from config import COLLECTION, DICT_PATH, SCORE_THRESHOLD, TOP_K
from rag.embed import embed_query
from rag.generate import generate
from rag.redact import redact
from rag.safety import ADVICE, is_clarify, is_out_of_scope, risk_type
from rag.store import qdrant

logger = logging.getLogger("rag_pipeline")
if not logger.handlers:
    fh = logging.FileHandler(Path(__file__).resolve().parent.parent / "logs" / "pipeline.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    logger.setLevel(logging.INFO)

CLARIFY_TEXT = "请补充具体疾病、药品或症状，例如“2型糖尿病常用什么药”“布洛芬和氨氯地平能一起吃吗”。"


class RAGPipeline:
    def __init__(self):
        self.dict = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
        self.names = sorted(self.dict.keys(), key=len, reverse=True)
        self.client = qdrant()

    def entities(self, text: str) -> list[str]:
        found, i = [], 0
        while i < len(text):
            hit = next((n for n in self.names if text.startswith(n, i)), None)
            if hit:
                found.append(hit)
                i += len(hit)
            else:
                i += 1
        return found

    def search(self, vector: list[float], entities: list[str]) -> tuple[list[dict], bool]:
        from qdrant_client.http import models as qm
        query_filter = None
        if entities:
            query_filter = qm.Filter(must=[qm.FieldCondition(key="entities",
                                                              match=qm.MatchAny(any=entities[:8]))])
        def _run(flt):
            try:
                res = self.client.query_points(
                    collection_name=COLLECTION, query=vector, limit=TOP_K,
                    query_filter=flt, with_payload=True,
                )
                return res.points
            except AttributeError:
                return self.client.search(collection_name=COLLECTION, query_vector=vector, limit=TOP_K,
                                          query_filter=flt, with_payload=True)
        points = _run(query_filter)
        filtered = bool(query_filter) and len(points) > 0
        if len(points) < 2:
            extra = _run(None)
            seen = {p.id for p in points}
            points += [p for p in extra if p.id not in seen][:TOP_K - len(points)]
        contexts = []
        for p in points:
            payload = p.payload or {}
            contexts.append({
                "chunk_id": payload.get("chunk_id", ""), "doc_id": payload.get("doc_id", ""),
                "title": payload.get("title", ""), "section": payload.get("section", ""),
                "source": payload.get("source", ""), "url": payload.get("url", ""),
                "text": payload.get("text", ""), "score": round(float(p.score), 4),
            })
        return contexts, filtered

    def answer(self, question: str) -> dict:
        total = time.perf_counter()
        t = time.perf_counter()
        text = re.sub(r"\s+", " ", (question or "").strip().replace("？", "?"))[:200]
        clean_text, redactions = redact(text)
        ents = self.entities(clean_text)
        preprocess_ms = round((time.perf_counter() - t) * 1000, 2)
        logger.info("q=%s entities=%s redactions=%s", clean_text, ents, redactions)

        timings = {"preprocess_ms": preprocess_ms, "embed_ms": 0.0, "search_ms": 0.0, "llm_ms": 0.0, "total_ms": 0.0}
        evidence: list[dict] = []
        base = {
            "question_id": uuid.uuid4().hex[:12], "question": clean_text,
            "redactions": redactions, "entities": ents, "evidence": evidence,
            "timings": timings, "mode": "none", "citations": 0, "removed_citations": 0,
        }

        rtype = risk_type(clean_text)
        if rtype:
            base.update({"status": "safety", "answer": f"【安全提示】{ADVICE[rtype]}\n\n本问题不提供具体用药建议，请及时就医。",
                         "confidence": 1.0})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base
        if is_clarify(clean_text, ents):
            base.update({"status": "clarify", "answer": CLARIFY_TEXT, "confidence": 0.0})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base
        if is_out_of_scope(clean_text):
            base.update({"status": "empty", "answer": "知识库仅覆盖人类医药资料，未收录该问题所需的证据。",
                         "confidence": 0.0})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base

        t = time.perf_counter()
        try:
            vector = embed_query(clean_text)
        except Exception as exc:
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            base.update({"status": "api_error", "answer": "向量化服务暂不可用，请稍后重试。", "error": str(exc), "confidence": 0.0})
            return base
        timings["embed_ms"] = round((time.perf_counter() - t) * 1000, 2)

        t = time.perf_counter()
        try:
            contexts, filtered = self.search(vector, ents)
        except Exception as exc:
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            base.update({"status": "api_error", "answer": "向量检索失败，请稍后重试。", "error": str(exc), "confidence": 0.0})
            return base
        timings["search_ms"] = round((time.perf_counter() - t) * 1000, 2)
        evidence.extend(contexts)
        best = contexts[0]["score"] if contexts else 0.0
        if not contexts or best < SCORE_THRESHOLD:
            base.update({"status": "empty",
                         "answer": f"知识库暂未收录与该问题足够相关的资料（最高相似度 {best:.2f}），建议换个问法或咨询医生。",
                         "confidence": best})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base

        t = time.perf_counter()
        answer, mode, removed, error = generate(clean_text, contexts)
        timings["llm_ms"] = round((time.perf_counter() - t) * 1000, 2)
        base.update({"status": "api_error" if error else "ok",
                     "answer": answer or "在线大模型暂不可用，已保留检索证据，请稍后重试。",
                     "mode": mode, "citations": len(re.findall(r"\[\d+\]", answer)),
                     "removed_citations": removed, "confidence": round(best, 3),
                     "entity_filter_used": filtered})
        if error:
            base["error"] = error
        timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
        logger.info("status=%s mode=%s best=%.3f", base["status"], base.get("mode"), best)
        return base

    def health(self) -> dict:
        info = {"collection": COLLECTION, "dict_entities": len(self.names), "threshold": SCORE_THRESHOLD}
        try:
            info["points"] = self.client.count(COLLECTION, exact=True).count
            info["qdrant"] = True
        except Exception:
            info["qdrant"] = False
        return info
