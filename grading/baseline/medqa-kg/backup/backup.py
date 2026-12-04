"""备份：打包代码/Schema/词典/原始语料/题库 → 敏感扫描 → dry-run 或 git 推送。"""
from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from backup.sensitive import scan_tree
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
    hits = scan_tree(BASE_DIR)
    report.append(f"敏感扫描命中: {len(hits)}")
    for hit in hits[:50]:
        report.append(f"  [{hit['type']}] {hit['file']}:{hit['line']} {hit['snippet']}")
    if hits and not dry_run:
        result = {"status": "blocked", "reason": "sensitive_scan_failed", "hits": len(hits),
                  "last_run": stamp, "last_file": None}
        REPORT_FILE.write_text("\n".join(report), encoding="utf-8")
        return _status(result)

    # 2) 打包
    with tarfile.open(package, "w:gz") as tar:
        for name in INCLUDE:
            path = BASE_DIR / name
            if path.exists():
                tar.add(path, arcname=name)
        for extra in (RAW_CORPUS, CLEAN_CORPUS, QUESTION_BANK):
            if extra.exists():
                tar.add(extra, arcname=str(extra.relative_to(BASE_DIR)))
        if ASSETS_DIR.exists():
            tar.add(ASSETS_DIR, arcname="resource/dict")
        if MODEL_DIR.exists():
            tar.add(MODEL_DIR, arcname="models/medical_ner_cls")
    size_mb = round(package.stat().st_size / 1024 / 1024, 2)
    report.append(f"备份包: {package.name} ({size_mb} MB)")

    # 3) git（dry_run 只演练）
    push_output = ""
    pushed = False
    if BACKUP_REPO:
        repo = Path(BACKUP_REPO)
        repo.mkdir(parents=True, exist_ok=True)
        if not (repo / ".git").exists():
            _git(["init"], repo)
        shutil.copy2(package, repo / package.name)
        if dry_run:
            push_output = "dry-run: skip git add/commit/push"
            report.append(push_output)
        else:
            for args in (["add", package.name], ["commit", "-m", f"backup {stamp}"], ["push"]):
                code, out = _git(args, repo)
                push_output += f"\n$ git {' '.join(args)}\n{out}"
                if code != 0:
                    break
            pushed = "git push" in push_output and "error" not in push_output.lower()
    else:
        push_output = "BACKUP_REPO 未配置，仅保留本地备份包"
        report.append(push_output)

    report.append(push_output)
    REPORT_FILE.write_text("\n".join(report), encoding="utf-8")
    result = {"status": "ok" if (dry_run or pushed) else "packaged", "trigger": trigger,
              "last_run": stamp, "last_file": package.name, "size_mb": size_mb,
              "sensitive_hits": len(hits), "dry_run": dry_run, "pushed": pushed,
              "repo": BACKUP_REPO}
    return _status(result)
