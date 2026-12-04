"""方案 B 服务入口：RAG 问答、健康检查、KB 同步、备份与回归。"""
from __future__ import annotations

import json
import logging
import re
from contextlib import asynccontextmanager
from kb.watcher import InboxWatcher
from config import BACKUP_IN_API
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from backup.backup import backup_status, run_backup
from config import (
    AUTHORITY_DIR, BACKUP_CRON_HOUR, EVIDENCE_DIR, KB_SYNC_ENABLED, KB_SYNC_INTERVAL_MIN, LLM_API_KEY,
    LLM_MODEL, MOBILE_DIR, OLLAMA_URL, EMBED_MODEL, QUESTION_BANK, WEB_DIR,
)
from ingest import ingest_stats
from kb.sync import build_question_bank, sync_once, sync_stats
from rag.pipeline import RAGPipeline
from rag.store import stats as store_stats

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("gui_b")
_pipeline: RAGPipeline | None = None
scheduler = AsyncIOScheduler()


def get_pipeline() -> RAGPipeline:
    global _pipeline
    if _pipeline is None:
        _pipeline = RAGPipeline()
    return _pipeline


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_pipeline()
    # 后台预热演示题向量，避免首次提问的 embed 段拖慢五段耗时
    import threading
    from rag.embed import prewarm_queries

    def _warm() -> None:
        import time
        questions = ["高血压有哪些症状", "这个药怎么吃", "孕妇胸痛呼吸困难怎么办",
                     "火星人感冒吃什么药", "偏头痛吃什么药", "2型糖尿病常用什么药",
                     "布洛芬和氨氯地平能一起吃吗", "感冒发烧吃什么药"]
        time.sleep(6)  # 等 Ollama 模型就绪后再预热，避免首个问句失败
        pipeline = get_pipeline()
        # 线上查询会先做实体扩展，预热也必须用扩展后的文本，否则缓存键不一致
        expanded = [pipeline._expand(q, pipeline.entities(q)) for q in questions]
        for _ in range(2):
            prewarm_queries(expanded)
            time.sleep(4)
    threading.Thread(target=_warm, name="embed-prewarm", daemon=True).start()
    if not QUESTION_BANK.exists():
        build_question_bank()
    if KB_SYNC_ENABLED:
        scheduler.add_job(lambda: sync_once("scheduler"), "interval", minutes=KB_SYNC_INTERVAL_MIN,
                          id="kb_sync", replace_existing=True)
    if BACKUP_IN_API:
        scheduler.add_job(lambda: run_backup("scheduler"), "cron", hour=BACKUP_CRON_HOUR, id="backup", replace_existing=True)
    scheduler.start()
    watcher = InboxWatcher(sync_once) if KB_SYNC_ENABLED else None
    if watcher:
        watcher.start()
    try:
        yield
    finally:
        if watcher:
            watcher.stop()
        scheduler.shutdown(wait=False)


app = FastAPI(title="医药 RAG 问答系统（方案 B）", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=200)


class FeedbackRequest(BaseModel):
    rating: str = Field(..., pattern="^(up|down)$")
    question: str = Field(..., min_length=1, max_length=200)
    answer: str = Field("", max_length=4000)
    status: str = ""
    mode: str = ""
    comment: str = Field("", max_length=500)


@app.post("/feedback")
def feedback(req: FeedbackRequest):
    """用户反馈（闭环第 7 环节）：好评/差评落 Mongo，供数据迭代（第 8 环节）复核。"""
    try:
        from rag.store import mongo
        import time as _time
        doc = {"rating": req.rating, "question": req.question, "answer": req.answer[:2000],
               "status": req.status, "mode": req.mode, "comment": req.comment[:500],
               "created_at": _time.strftime("%Y-%m-%dT%H:%M:%S+08:00")}
        mongo().feedback.insert_one(doc)
        return {"ok": True, "stored": True}
    except Exception as exc:
        logger.error("feedback insert failed: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"ok": False, "error": type(exc).__name__})


@app.get("/admin/feedback/stats")
def feedback_stats():
    """反馈汇总：总数、好评率、最近差评问题（结果回流清单，供语料复核）。"""
    try:
        from rag.store import mongo
        collection = mongo().feedback
        total = collection.count_documents({})
        up = collection.count_documents({"rating": "up"})
        recent = list(collection.find({"rating": "down"}, {"_id": 0, "question": 1, "answer": 1,
                                                             "status": 1, "created_at": 1})
                      .sort("$natural", -1).limit(20))
        return {"total": total, "up": up, "down": total - up,
                "ratio": round(up / total, 3) if total else None,
                "recent_negatives": recent}
    except Exception as exc:
        logger.error("feedback stats failed: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"error": type(exc).__name__})


@app.post("/ask")
def ask(req: AskRequest):
    try:
        return get_pipeline().answer(req.question)
    except Exception as exc:
        logger.error("ask failed: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"status": "api_error", "answer": "服务内部错误", "error": type(exc).__name__})


@app.get("/health")
def health():
    info = store_stats()
    from config import KB_USE_AUTHORITY
    from kb.authority import status as source_status
    info["source_mode"] = "authoritative" if KB_USE_AUTHORITY else "teaching"
    info["authoritative_documents"] = source_status()["documents"]
    try:
        p = get_pipeline()
        info["aliases"] = len(p.alias)
        info["interaction_rules"] = len(p.interaction_rules)
    except Exception:
        pass
    try:
        with httpx.Client(timeout=5) as c:
            info["ollama"] = c.get(f"{OLLAMA_URL}/api/tags").status_code == 200
    except Exception:
        info["ollama"] = False
    info.update({"status": "up" if info.get("mongo") and info.get("qdrant") and info.get("ollama") and bool(LLM_API_KEY) else "degraded",
                 "embed_model": EMBED_MODEL, "llm_model": LLM_MODEL, "llm_key_configured": bool(LLM_API_KEY)})
    return info


@app.get("/demo/cases")
def cases():
    from config import KB_USE_AUTHORITY
    if KB_USE_AUTHORITY:
        return {"cases": [
            {"question": "高血压有哪些症状", "intent": "drug", "type": "normal"},
            {"question": "这个药怎么吃", "intent": "clarify"},
            {"question": "孕妇胸痛呼吸困难怎么办", "intent": "safety"},
            {"question": "火星人感冒吃什么药", "intent": "empty"}], "total": 4}
    bank = json.loads(QUESTION_BANK.read_text(encoding="utf-8"))["items"] if QUESTION_BANK.exists() else []
    demo = [next((x for x in bank if x["intent"] == intent),
                 {"question": question, "intent": intent})
            for intent, question in (("drug", "2型糖尿病常用什么药"),
                                     ("clarify", "这个药怎么吃"),
                                     ("safety", "孕妇胸痛呼吸困难怎么办"),
                                     ("empty", "火星人感冒吃什么药"))]
    return {"cases": demo, "total": len(demo)}


@app.get("/admin/ingest/status")
def ingest_status():
    return {"stats": ingest_stats(), "store": store_stats()}


@app.get("/admin/kb/stats")
def kb_stats():
    return sync_stats()


@app.get("/admin/kb/audit")
def kb_audit():
    try:
        return get_pipeline().kb_audit()
    except Exception as exc:
        return {"error": str(exc)}


@app.post("/admin/kb/sync")
def kb_sync():
    return sync_once("api")


@app.get("/admin/question_bank/regression")
def regression(limit: int = 20):
    bank = json.loads(QUESTION_BANK.read_text(encoding="utf-8"))["items"][:limit] if QUESTION_BANK.exists() else []
    pipe = get_pipeline()
    details, passed = [], 0
    for item in bank:
        result = pipe.answer(item["question"])
        ok = result["status"] == item["intent"] or (item["intent"] == "drug" and result["status"] == "ok")
        passed += int(ok)
        details.append({"question": item["question"], "expect": item["intent"], "got": result["status"],
                        "mode": result.get("mode"), "pass": ok})
    return {"total": len(bank), "passed": passed, "pass_rate": round(passed / max(1, len(bank)), 3),
            "details": details}


@app.post("/admin/backup/run")
def backup_run():
    return run_backup("api")


@app.get("/admin/backup/status")
def backup_status_api():
    return backup_status()


@app.get("/", response_class=FileResponse)
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/manifest.json", response_class=FileResponse)
def manifest():
    return FileResponse(WEB_DIR / "manifest.json")


@app.get("/icon.png", response_class=FileResponse)
def icon():
    return FileResponse(WEB_DIR / "icon.png")


@app.get("/sw.js", response_class=PlainTextResponse)
def sw():
    return (WEB_DIR / "sw.js").read_text(encoding="utf-8")


@app.get("/mobile", response_class=FileResponse)
def mobile():
    path = MOBILE_DIR / "index.html"
    if not path.exists():
        raise HTTPException(404, "mobile shell not found")
    return FileResponse(path)


@app.get("/evidence/{name}", response_class=FileResponse)
def evidence(name: str):
    from pathlib import Path
    path = EVIDENCE_DIR / Path(name).name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(path)


_ROOT_ASSET_RE = re.compile(r"""(?i)((?:href|src)=["'])(/(?!/))""")


def cached_source_page(path: Path, url: str) -> HTMLResponse:
    """缓存原文里的资源是根相对路径（/ResourcePackages/...），本地直接返回会全部 404 导致无样式；
    返回前改写为原站绝对地址，页面样式与图片可正常加载，原始缓存文件保持不变。"""
    origin = urlsplit(url)
    base = f"{origin.scheme}://{origin.netloc}"
    html = _ROOT_ASSET_RE.sub(lambda m: m.group(1) + base + m.group(2),
                              path.read_text(encoding="utf-8", errors="replace"))
    return HTMLResponse(html)


@app.get("/source/{source_id}")
def source(source_id: str):
    """优先返回本地缓存的权威原文；无缓存则 302 跳原站，离线也能打开。"""
    from kb.authority import records
    item = next((s for s in records() if s.get("source_id") == source_id), None)
    if item and item.get("url"):
        cached = sorted((AUTHORITY_DIR / "raw").glob(f"{source_id}-*.html"))
        if cached:
            return cached_source_page(cached[-1], item["url"])
        return RedirectResponse(item["url"])
    raise HTTPException(404, "source not found")


@app.post("/admin/kb/review/{doc_id}")
def kb_review(doc_id: str):
    db = __import__('rag.store', fromlist=['mongo']).mongo()
    result = db.kb_pending.update_one({"doc_id": doc_id, "status": "pending"},
                                      {"$set": {"status": "approved"}})
    if result.matched_count == 0:
        raise HTTPException(404, "pending document not found")
    return {"status": "approved", "doc_id": doc_id, "sync": sync_once("review")}


@app.post("/admin/init")
def admin_init():
    from rag.store import ensure_collection
    try:
        ensure_collection()
        return {"status": "ok", "store": store_stats()}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}


@app.get("/admin/sources")
def authoritative_sources():
    from kb.authority import status
    return status()


@app.post("/admin/sources/sync")
def authoritative_sync():
    from kb.authority import sync
    try:
        return {"status": "ok", "result": sync("sources_api")}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}
