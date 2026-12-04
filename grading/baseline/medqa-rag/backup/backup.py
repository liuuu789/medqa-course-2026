"""方案 B 备份：代码 + Qdrant 快照 + 原始/清洗语料 + 切块 + 题库，先脱敏扫描再打包。"""
from __future__ import annotations

import json
import subprocess
import tarfile
import time
from pathlib import Path

from backup.sensitive import scan_tree
from config import (
    BACKUP_DIR, BACKUP_DRY_RUN, BACKUP_REPO, BASE_DIR, CLEAN_CORPUS, CHUNKS_FILE, CORPUS_DIR, EVIDENCE_DIR,
    LOG_DIR, QUESTION_BANK, RAW_CORPUS,
)

STATUS_FILE = LOG_DIR / "backup_status.json"
REPORT_FILE = EVIDENCE_DIR / "backup-report.txt"
INCLUDE = ["config.py", "parser.py", "clean.py", "ingest.py", "retention.py", "GUI.py", "corpus_gen.py", "bootstrap.py",
           "rag", "kb", "web", "mobile", "docs", "requirements.txt", "Dockerfile",
           "backup/__init__.py", "backup/backup.py", "backup/scheduler.py", "backup/sensitive.py",
           "docker-compose.yml", "verify.py", "verify.ps1", "verify.sh", "up.ps1", "up.sh", ".dockerignore"]


def _status(data: dict | None = None) -> dict:
    if data is not None:
        STATUS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data
    return json.loads(STATUS_FILE.read_text(encoding="utf-8")) if STATUS_FILE.exists() else {
        "last_run": None, "last_file": None, "status": "never"}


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
    report = [f"备份时间: {time.strftime('%Y-%m-%d %H:%M:%S')}", f"触发: {trigger}", f"dry_run: {dry_run}"]

    hits = scan_tree(BASE_DIR)
    report.append(f"敏感扫描命中: {len(hits)}")
    for hit in hits[:30]:
        report.append(f"  [{hit['type']}] {hit['file']}:{hit['line']} {hit['snippet']}")
    if hits and not dry_run:
        REPORT_FILE.write_text("\n".join(report), encoding="utf-8")
        return _status({"status": "blocked", "reason": "sensitive_scan_failed", "hits": len(hits),
                        "last_run": stamp, "last_file": None})

    with tarfile.open(package, "w:gz") as tar:
        for name in INCLUDE:
            path = BASE_DIR / name
            if path.exists():
                tar.add(path, arcname=name)
        for extra in (RAW_CORPUS, CLEAN_CORPUS, CHUNKS_FILE, QUESTION_BANK):
            if extra.exists():
                tar.add(extra, arcname=str(extra.relative_to(BASE_DIR)))
    size_mb = round(package.stat().st_size / 1024 / 1024, 2)
    report.append(f"备份包: {package.name} ({size_mb} MB)")

    pushed, output = False, ""
    if BACKUP_REPO and not dry_run:
        repo = Path(BACKUP_REPO)
        repo.mkdir(parents=True, exist_ok=True)
        if not (repo / ".git").exists():
            _git(["init"], repo)
        (repo / package.name).write_bytes(package.read_bytes())
        for args in (["add", package.name], ["commit", "-m", f"backup {stamp}"], ["push"]):
            code, out = _git(args, repo)
            output += f"$ git {' '.join(args)}\n{out}\n"
            if code != 0:
                break
        pushed = "error" not in output.lower()
    else:
        output = "dry-run: 仅本地打包，不执行 git push" if dry_run else "BACKUP_REPO 未配置"
    report.append(output)
    REPORT_FILE.write_text("\n".join(report), encoding="utf-8")
    return _status({"status": "ok" if (dry_run or pushed) else "packaged", "trigger": trigger, "last_run": stamp,
                    "last_file": package.name, "size_mb": size_mb, "sensitive_hits": len(hits),
                    "dry_run": dry_run, "pushed": pushed})
