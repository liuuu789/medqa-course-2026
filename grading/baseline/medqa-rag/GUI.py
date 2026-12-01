"""方案 B 服务入口：RAG 问答、健康检查、KB 同步、备份与回归。"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from backup.backup import backup_status, run_backup
from config import (
    BACKUP_CRON_HOUR, EVIDENCE_DIR, KB_SYNC_ENABLED, KB_SYNC_INTERVAL_MIN, LLM_API_KEY, LLM_MODEL,
    MOBILE_DIR, OLLAMA_URL, EMBED_MODEL, QUESTION_BANK, WEB_DIR,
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
    if not QUESTION_BANK.exists():
        build_question_bank()
    if KB_SYNC_ENABLED:
        scheduler.add_job(lambda: sync_once("scheduler"), "interval", minutes=KB_SYNC_INTERVAL_MIN,
                          id="kb_sync", replace_existing=True)
    scheduler.add_job(lambda: run_backup("scheduler"), "cron", hour=BACKUP_CRON_HOUR, id="backup", replace_existing=True)
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="医药 RAG 问答系统（方案 B）", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=200)


@app.post("/ask")
def ask(req: AskRequest):
    try:
        return get_pipeline().answer(req.question)
    except Exception as exc:
        logger.exception("ask failed")
        return JSONResponse(status_code=500, content={"status": "api_error", "answer": "服务内部错误", "error": str(exc)})


@app.get("/health")
def health():
    info = store_stats()
    try:
        with httpx.Client(timeout=5) as c:
            info["ollama"] = c.get(f"{OLLAMA_URL}/api/tags").status_code == 200
    except Exception:
        info["ollama"] = False
    info.update({"status": "up" if info.get("mongo") and info.get("qdrant") else "degraded",
                 "embed_model": EMBED_MODEL, "llm_model": LLM_MODEL, "llm_key_configured": bool(LLM_API_KEY)})
    return info


@app.get("/demo/cases")
def cases():
    bank = json.loads(QUESTION_BANK.read_text(encoding="utf-8"))["items"] if QUESTION_BANK.exists() else []
    demo = [x for x in bank if x["intent"] in ("drug", "clarify", "safety", "empty")][:8]
    return {"cases": demo, "total": len(demo)}


@app.get("/admin/ingest/status")
def ingest_status():
    return {"stats": ingest_stats(), "store": store_stats()}


@app.get("/admin/kb/stats")
def kb_stats():
    return sync_stats()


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
