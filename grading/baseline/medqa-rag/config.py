"""方案 B 配置：Qdrant / Ollama 向量化 / 在线 OpenAI 兼容 LLM / MongoDB。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MONGO_URI = os.getenv("MONGO_URI", "mongodb://medical:medical_dev_pwd@localhost:27017/medical_rag?authSource=admin")
MONGO_DB = os.getenv("MONGO_DB", "medical_rag")

QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "")
# 非空时使用 qdrant-client 嵌入式模式（本机没有 Qdrant 服务时用），留空则连 QDRANT_URL
_qdrant_local = os.getenv("QDRANT_LOCAL_PATH", "").strip()
QDRANT_LOCAL_PATH = str(BASE_DIR / _qdrant_local) if _qdrant_local else ""
COLLECTION = os.getenv("COLLECTION", "med_docs")

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
EMBED_MODEL = os.getenv("EMBED_MODEL", "qwen3-embedding:0.6b")
EMBED_BATCH = int(os.getenv("EMBED_BATCH", "16"))
EMBED_DIM = int(os.getenv("EMBED_DIM", "1024"))

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "60"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.2"))
EXTRACTIVE_FALLBACK = os.getenv("EXTRACTIVE_FALLBACK", "true").lower() == "true"

TOP_K = int(os.getenv("TOP_K", "5"))
SCORE_THRESHOLD = float(os.getenv("SCORE_THRESHOLD", "0.35"))
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "320"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "40"))

CORPUS_DIR = BASE_DIR / "data" / "corpus"
RAW_CORPUS = CORPUS_DIR / "raw_docs.jsonl"
CLEAN_CORPUS = CORPUS_DIR / "clean_docs.jsonl"
CHUNKS_FILE = CORPUS_DIR / "chunks.jsonl"
QUESTION_BANK = CORPUS_DIR / "question_bank.json"
DICT_PATH = BASE_DIR / "resource" / "dict" / "entity_dict.json"
INBOX_DIR = BASE_DIR / "data" / "inbox"
LOG_DIR = BASE_DIR / "logs"
EVIDENCE_DIR = BASE_DIR / "evidence"
WEB_DIR = BASE_DIR / "web"
MOBILE_DIR = BASE_DIR / "mobile"
BACKUP_DIR = BASE_DIR / "backup" / "packages"

KB_SYNC_ENABLED = os.getenv("KB_SYNC_ENABLED", "true").lower() == "true"
KB_SYNC_INTERVAL_MIN = int(os.getenv("KB_SYNC_INTERVAL_MIN", "10"))
BACKUP_DRY_RUN = os.getenv("BACKUP_DRY_RUN", "true").lower() == "true"
BACKUP_CRON_HOUR = int(os.getenv("BACKUP_CRON_HOUR", "2"))
BACKUP_REPO = os.getenv("BACKUP_REPO", "")

APP_HOST = os.getenv("APP_HOST", "0.0.0.0")
APP_PORT = int(os.getenv("APP_PORT", "8001"))

for _d in (CORPUS_DIR, DICT_PATH.parent, INBOX_DIR, LOG_DIR, EVIDENCE_DIR, BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)
