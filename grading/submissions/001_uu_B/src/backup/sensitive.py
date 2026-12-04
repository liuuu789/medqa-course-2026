"""扫描实际待备份文件，报告只记类型与位置，不记录命中原文。"""
from __future__ import annotations
import re
import json
from pathlib import Path
PATTERNS = {
    "api_key": re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "phone": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "id_card": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
}
# 链接里的长数字（如医院 PDF 文件名中的日期流水号）不是证件号，扫描前先剥离
URL_RE = re.compile(r"https?://\S+", re.I)
# 大陆身份证校验位：只有真正合法的 18 位号码才告警，避免版本号/文件名误报
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"
EXCLUDED={".git",".venv","__pycache__","models","qdrant_local","node_modules"}


def valid_id_card(value: str) -> bool:
    """按 GB 11643 校验位判断是否为合法身份证号。"""
    text = str(value or "").strip()
    if len(text) != 18:
        return False
    try:
        total = sum(int(text[index]) * _ID_WEIGHTS[index] for index in range(17))
    except ValueError:
        return False
    return _ID_CHECK[total % 11] == text[-1].upper()
def excluded(path: Path) -> bool:
    return (any(p in EXCLUDED for p in path.parts) or path.name == ".env"
            or (path.name.startswith(".env.") and path.name != ".env.example")
            or path.suffix.lower() in {".pt",".pth",".pyc",".sqlite3",".pem",".key"})
def scan_file(path: Path) -> list[dict]:
    hits=[]
    if path.suffix.lower() in {".png",".jpg",".jpeg",".gif",".ico"}:
        return hits
    try:
        with path.open(encoding="utf-8",errors="strict") as stream:
            for number,line in enumerate(stream,1):
                if path.suffix.lower() == ".jsonl":
                    try:
                        data = json.loads(line)
                        def text_values(value, key=""):
                            if isinstance(value, dict):
                                return " ".join(text_values(item, name) for name, item in value.items())
                            if isinstance(value, list):
                                return " ".join(text_values(item) for item in value)
                            if key in {"doc_id", "chunk_id", "content_hash", "sha256", "source_doc", "source_hash", "id_sha256"} and re.fullmatch(r"(?:[a-fA-F0-9]{16}|[a-fA-F0-9]{32}|[a-fA-F0-9]{64})", str(value)):
                                return ""
                            return str(value)
                        line = text_values(data)
                    except (ValueError, TypeError):
                        pass  # 无法解析时仍扫描整行，不能静默跳过。
                # JSON缩进文件也只豁免明确哈希字段的完整16/32/64位十六进制值。
                # 姓名、正文和18位证件号仍逐行扫描。
                if path.suffix.lower() == ".json":
                    line = re.sub(
                        r'("(?:doc_id|chunk_id|content_hash|sha256|source_doc|source_hash|id_sha256)"\s*:\s*")'
                        r'(?:[a-fA-F0-9]{16}|[a-fA-F0-9]{32}|[a-fA-F0-9]{64})(")',
                        r'\1[HASH]\2', line)
                for name,pattern in PATTERNS.items():
                    # 手机号/证件号不扫 URL；证件号还要通过校验位，避免文件名误报
                    target = URL_RE.sub("", line) if name in {"phone", "id_card"} else line
                    matches = pattern.findall(target)
                    if name == "id_card":
                        matched = any(valid_id_card(item) for item in matches)
                    else:
                        matched = bool(matches)
                    if matched:
                        hits.append({"type":name,"file":str(path),"line":number,"snippet":"[REDACTED]"})
    except (OSError,UnicodeError):
        hits.append({"type":"unreadable","file":str(path),"line":0,"snippet":"[REDACTED]"})
    return hits
def scan_tree(root: Path,max_files: int | None=None) -> list[dict]:
    import os
    hits=[]
    for parent,dirs,files in os.walk(root):
        dirs[:]=[d for d in dirs if d not in EXCLUDED]
        for name in files:
            path=Path(parent)/name
            if not excluded(path):
                hits.extend(scan_file(path))
    return hits
