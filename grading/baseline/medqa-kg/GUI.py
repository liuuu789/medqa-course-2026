"""方案 A 服务入口：问答 API、健康检查、演示用例、运维接口与静态页面。"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from backup.backup import run_backup, backup_status
from config import (
    BACKUP_CRON_HOUR, EVIDENCE_DIR, KB_SYNC_ENABLED, KB_SYNC_INTERVAL_MIN, MOBILE_DIR, MODEL_DIR, WEB_DIR,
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
    scheduler.add_job(lambda: run_backup("scheduler"), "cron", hour=BACKUP_CRON_HOUR,
                      id="backup", replace_existing=True)
    scheduler.start()
    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="医药知识图谱问答系统（方案 A）", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=200)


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
        except Exception:
            checks["mongodb"] = False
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


@app.get("/admin/question_bank/regression")
def regression(limit: int = 30):
    bank = load_bank()[:max(1, limit)]
    engine = get_engine()
    passed = 0
    details = []
    for item in bank:
        result = engine.answer(item["question"])
        ok = result["status"] == "ok" and result["intent"] == item["intent"]
        passed += int(ok)
        details.append({"qid": item["qid"], "question": item["question"], "expect": item["intent"],
                        "got": result["intent"], "status": result["status"], "pass": ok})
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
    path = EVIDENCE_DIR / Path(name).name
    if not path.exists():
        raise HTTPException(404, "evidence not found")
    return FileResponse(path)
