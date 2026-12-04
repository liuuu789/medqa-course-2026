"""备份：打包代码/Schema/词典/原始语料/题库 → 敏感扫描 → dry-run 或 git 推送。"""
from __future__ import annotations

import json
import logging
from tempfile import TemporaryDirectory
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from backup.sensitive import scan_tree, excluded
from config import (
    ASSETS_DIR, BACKUP_DIR, BACKUP_DRY_RUN, BACKUP_REPO, BASE_DIR, CLEAN_CORPUS, CORPUS_DIR,
    EVIDENCE_DIR, LOG_DIR, MODEL_DIR, QUESTION_BANK, RAW_CORPUS,
)

STATUS_FILE = LOG_DIR / "backup_status.json"
REPORT_FILE = EVIDENCE_DIR / "backup-report.txt"
INCLUDE = [
    "config.py", "schema.py", "parser.py", "clean.py", "segment.py", "assets.py", "ingest.py", "retention.py",
    "build_graph.py", "train.py", "qa_service.py", "GUI.py", "models.py", "corpus_gen.py", "bootstrap.py",
    "kb", "web", "mobile", "docs", "requirements.txt", "Dockerfile", "docker-compose.yml",
    "backup/__init__.py", "backup/backup.py", "backup/scheduler.py", "backup/sensitive.py",
    "verify.py", "verify.ps1", "verify.sh", "up.ps1", "up.sh", ".dockerignore",
]


def _status(data: dict | None = None) -> dict:
    if data is not None:
        STATUS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data
    if STATUS_FILE.exists():
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    return {"last_run": None, "last_file": None, "status": "never"}


def backup_status() -> dict:
    return _status()


def _git(args: list[str], cwd: Path) -> tuple[int, str]:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def run_backup(trigger: str = "manual", dry_run: bool | None = None) -> dict:
    dry_run = BACKUP_DRY_RUN if dry_run is None else dry_run
    stamp = time.strftime("%Y%m%d-%H%M%S")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    package = BACKUP_DIR / f"backup-{stamp}.tar.gz"
    report: list[str] = [f"备份时间: {time.strftime('%Y-%m-%d %H:%M:%S')}", f"触发方式: {trigger}",
                         f"dry_run: {dry_run}"]

    # 1) 敏感扫描（代码 + 文档，排除数据与模型）
    import shutil
    with TemporaryDirectory(prefix="medqa-backup-") as temporary:
        stage = Path(temporary)
        names = [*INCLUDE, "resource/dict", "resource/authority", "data/authority/state.json", "data/authority/chunks.json", ".env.example", "NOTES.md", "backup/publish.py", "backup/healthcheck.py", "acceptance.py", "evaluate_models.py"]
        names += [str(p.relative_to(BASE_DIR)) for p in (RAW_CORPUS, CLEAN_CORPUS, QUESTION_BANK) if p.exists()]
        if (BASE_DIR / "data/corpus/triples.jsonl").exists():
            names.append("data/corpus/triples.jsonl")
        for name in names:
            origin = BASE_DIR / name
            candidates = origin.rglob("*") if origin.is_dir() else [origin]
            for path in candidates:
                if path.is_file() and not excluded(path.relative_to(BASE_DIR)):
                    target = stage / path.relative_to(BASE_DIR)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
        summary = {"trigger": trigger, "dry_run": dry_run, "created": stamp, "logs": {}}
        for log in LOG_DIR.glob("*.log"):
            counts = {"lines": 0, "errors": 0, "warnings": 0}
            with log.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    counts["lines"] += 1
                    counts["errors"] += int("ERROR" in line)
                    counts["warnings"] += int("WARNING" in line)
            summary["logs"][log.name] = counts
        (stage / "log-summary.json").write_text(json.dumps(summary), encoding="utf-8")
        hits = scan_tree(stage)
        report.append(f"敏感扫描命中: {len(hits)}")
        for hit in hits[:50]:
            report.append(f"  [{hit['type']}] {Path(hit['file']).relative_to(stage)}:{hit['line']}")
        if hits:
            logging.getLogger("backup").error("backup blocked: sensitive_hits=%s", len(hits))
            REPORT_FILE.write_text("\n".join(report), encoding="utf-8")
            return _status({"status": "blocked", "reason": "sensitive_scan_failed",
                            "sensitive_hits": len(hits), "last_run": stamp, "last_file": None,
                            "dry_run": dry_run, "pushed": False})
        with tarfile.open(package, "w:gz") as tar:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    tar.add(path, arcname=path.relative_to(stage).as_posix(), recursive=False)
    size_mb = round(package.stat().st_size / 1024 / 1024, 2)
    report.append(f"备份包: {package.name} ({size_mb} MB)")

    # 3) git（dry_run 只演练）
    from backup.publish import publish_package
    delivery = publish_package(package, dry_run)
    report.append(delivery["message"])
    REPORT_FILE.write_text("\n".join(report), encoding="utf-8")
    return _status({
        "status": "ok" if dry_run or delivery["pushed"] else "packaged",
        "trigger": trigger, "last_run": stamp, "last_file": package.name,
        "size_mb": size_mb, "sensitive_hits": len(hits),
        "dry_run": dry_run, "pushed": delivery["pushed"], "delivery": delivery["state"],
    })
