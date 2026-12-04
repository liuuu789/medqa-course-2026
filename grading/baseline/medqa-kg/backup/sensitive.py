"""敏感信息扫描：用于备份推送前的强制检查。"""
from __future__ import annotations

import re
from pathlib import Path

PATTERNS = {
    "api_key": re.compile(r"(sk-[A-Za-z0-9]{16,}|api[_-]?key\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{16,})", re.I),
    "private_key": re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "password": re.compile(r"(password|passwd|pwd)\s*[=:]\s*['\"]?[^\s'\"]{6,}", re.I),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "id_card": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
}

SKIP_SUFFIX = {".pyc", ".png", ".jpg", ".jpeg", ".gif", ".pt", ".gz", ".zip", ".jsonl"}


def scan_file(path: Path) -> list[dict]:
    if path.suffix.lower() in SKIP_SUFFIX:
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    hits = []
    for name, pattern in PATTERNS.items():
        for m in pattern.finditer(text):
            snippet = m.group(0)[:60]
            if name == "password" and any(x in snippet.lower() for x in ("medical_dev_pwd", "example", "xxxx")):
                continue
            hits.append({"type": name, "file": str(path), "line": text[:m.start()].count("\n") + 1,
                         "snippet": snippet[:12] + "***"})
    return hits


def scan_tree(root: Path, max_files: int = 5000) -> list[dict]:
    hits: list[dict] = []
    for i, path in enumerate(root.rglob("*")):
        if i > max_files:
            break
        if path.is_file() and not any(part in (".venv", "__pycache__", "data", "models", "logs", "backup")
                                      for part in path.parts):
            hits.extend(scan_file(path))
    return hits
