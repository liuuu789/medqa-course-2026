"""方案 A 服务入口：问答 API、健康检查、演示用例、运维接口与静态页面。"""
from __future__ import annotations

import json
import logging
import re
from contextlib import asynccontextmanager
from kb.watcher import InboxWatcher
from config import BACKUP_IN_API
from pathlib import Path
from urllib.parse import urlsplit

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field

from backup.backup import run_backup, backup_status
from config import (
    AUTHORITY_DIR, BACKUP_CRON_HOUR, EVIDENCE_DIR, KB_SYNC_ENABLED, KB_SYNC_INTERVAL_MIN, MOBILE_DIR,
    MODEL_DIR, WEB_DIR,
)
from kb import auto_add
from kb.question_bank import demo_cases, load_bank
from qa_service import QAEngine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("gui")

_engine: QAEngine | None = None
scheduler = AsyncIOScheduler()


def get_engine() -> QAEngine:
    global _engine
    if _engine is None:
        _engine = QAEngine()
    return _engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_engine()
    if KB_SYNC_ENABLED:
        scheduler.add_job(lambda: auto_add.sync_once("scheduler"), "interval",
                          minutes=KB_SYNC_INTERVAL_MIN, id="kb_sync", replace_existing=True)
    if BACKUP_IN_API:
        scheduler.add_job(lambda: run_backup("scheduler"), "cron", hour=BACKUP_CRON_HOUR,
                          id="backup", replace_existing=True)
    scheduler.start()
    watcher = InboxWatcher(auto_add.sync_once) if KB_SYNC_ENABLED else None
    if watcher:
        watcher.start()
    try:
        yield
    finally:
        if watcher:
            watcher.stop()
        scheduler.shutdown(wait=False)


app = FastAPI(title="医药知识图谱问答系统（方案 A）", version="1.0.0", lifespan=lifespan)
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
        import time as _time
        from kb.auto_add import get_mongo
        doc = {"rating": req.rating, "question": req.question, "answer": req.answer[:2000],
               "status": req.status, "mode": req.mode, "comment": req.comment[:500],
               "created_at": _time.strftime("%Y-%m-%dT%H:%M:%S+08:00")}
        get_mongo().feedback.insert_one(doc)
        return {"ok": True, "stored": True}
    except Exception as exc:
        logging.error("feedback insert failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail=type(exc).__name__)


@app.get("/admin/feedback/stats")
def feedback_stats():
    """反馈汇总：总数、好评率、最近差评问题（结果回流清单，供语料复核）。"""
    try:
        from kb.auto_add import get_mongo
        collection = get_mongo().feedback
        total = collection.count_documents({})
        up = collection.count_documents({"rating": "up"})
        recent = list(collection.find({"rating": "down"}, {"_id": 0, "question": 1, "answer": 1,
                                          "status": 1, "created_at": 1})
                      .sort("$natural", -1).limit(20))
        return {"total": total, "up": up, "down": total - up,
                "ratio": round(up / total, 3) if total else None,
                "recent_negatives": recent}
    except Exception as exc:
        logging.error("feedback stats failed: %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail=type(exc).__name__)


@app.post("/ask")
def ask(req: AskRequest):
    return get_engine().answer(req.question)


@app.get("/health")
def health():
    try:
        engine = get_engine()
        checks = engine.health()
        try:
            db = auto_add.get_mongo()
            checks["mongodb"] = db.command("ping").get("ok") == 1
            checks["clean_logs"] = db.clean_logs.count_documents({})
            # 前端展示以 Mongo 永久集合为准，避免只读本地旧文件导致数量偏小
            checks["raw_docs"] = db.raw_kb.count_documents({})
            checks["clean_docs"] = db.clean_kb.count_documents({})
        except Exception:
            checks["mongodb"] = False
        from config import KB_USE_AUTHORITY
        from kb.authority import status as source_status
        checks["source_mode"] = "authoritative" if KB_USE_AUTHORITY else "teaching"
        checks["authoritative_documents"] = source_status()["documents"]
        checks["status"] = "up" if checks.get("mongodb") and checks.get("neo4j") else "degraded"
        return checks
    except Exception as exc:
        return JSONResponse(status_code=503, content={"status": "down", "error": str(exc)})


@app.get("/demo/cases")
def cases():
    return {"cases": demo_cases(), "total": len(demo_cases())}


@app.get("/admin/kb/stats")
def kb_stats():
    return auto_add.stats()


@app.get("/admin/kb/audit")
def kb_audit():
    try:
        return get_engine().kb_audit()
    except Exception as exc:
        return {"error": str(exc)}


@app.post("/admin/kb/sync")
def kb_sync():
    return auto_add.sync_once("api")


@app.get("/admin/graph/audit")
def graph_audit():
    try:
        from build_graph import audit
        return audit()
    except Exception as exc:
        return {"error": str(exc)}


@app.post("/admin/graph/repair")
def graph_repair():
    try:
        from build_graph import repair
        return repair()
    except Exception as exc:
        return {"error": str(exc)}


@app.get("/admin/model/metrics")
def model_metrics():
    path = MODEL_DIR / "metrics.json"
    curve = MODEL_DIR / "train_curve.json"
    return {
        "metrics": json.loads(path.read_text(encoding="utf-8")) if path.exists() else {},
        "curve": json.loads(curve.read_text(encoding="utf-8")) if curve.exists() else {},
    }


EXTENDED_INTENTS = {"ask_complication", "ask_plan", "ask_cycle", "ask_interaction", "ask_disease"}


@app.get("/admin/question_bank/regression")
def regression(limit: int = 30):
    bank = load_bank()[:max(1, limit)]
    engine = get_engine()
    passed = 0
    details = []
    for item in bank:
        result = engine.answer(item["question"])
        entity_match = item["entity"] in {entity["text"] for entity in result.get("entities", [])}
        has_evidence = bool(result.get("evidence", {}).get("rows"))
        ok = result["status"] == "ok" and result["intent"] == item["intent"] and entity_match and has_evidence
        passed += int(ok)
        details.append({"qid": item["qid"], "question": item["question"], "expect": item["intent"],
                        "got": result["intent"], "status": result["status"], "entity_match": entity_match, "has_evidence": has_evidence, "pass": ok})
    core = [row for row in details if row["expect"] not in EXTENDED_INTENTS]
    extended = [row for row in details if row["expect"] in EXTENDED_INTENTS]
    core_passed = sum(1 for row in core if row["pass"])
    extended_passed = sum(1 for row in extended if row["pass"])
    return {"total": len(bank), "passed": passed,
            "pass_rate": round(core_passed / max(1, len(core)), 4),
            "core_total": len(core), "core_passed": core_passed,
            "extended_total": len(extended), "extended_passed": extended_passed,
            "overall_pass_rate": round(passed / max(1, len(bank)), 4),
            "note": "pass_rate 只统计核心四类（问药/症状/检查/预防）；待扩展五类单列，无证据时明确拒答，不计入核心通过率。",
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
    """优先打开本地缓存的权威原文；没有缓存则 302 跳原站，保证离线也能查看。"""
    from kb.authority import records
    item = next((r for r in records() if r.get("source_id") == source_id), None)
    if item is None:
        raise HTTPException(404, "source not found")
    cached = sorted((AUTHORITY_DIR / "raw").glob(f"{source_id}-*.html"))
    if cached:
        return cached_source_page(cached[-1], item["url"])
    return RedirectResponse(item["url"])


@app.get("/evidence/{name}", response_class=FileResponse)
def evidence(name: str):
    path = EVIDENCE_DIR / Path(name).name
    if not path.exists():
        raise HTTPException(404, "evidence not found")
    return FileResponse(path)


@app.post("/admin/kb/review/{doc_id}")
def kb_review(doc_id: str):
    db = auto_add.get_mongo()
    result = db.kb_pending.update_one({"doc_id": doc_id, "status": "pending"},
                                      {"$set": {"status": "approved"}})
    if result.matched_count == 0:
        raise HTTPException(404, "pending document not found")
    return {"status": "approved", "doc_id": doc_id, "sync": auto_add.sync_once("review")}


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
