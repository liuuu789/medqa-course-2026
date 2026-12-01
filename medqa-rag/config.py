"""方案 B 配置：Qdrant / Ollama 向量化 / 在线 OpenAI 兼容 LLM / MongoDB。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

def env(name: str, default: str = "") -> str:
    """空模板按默认值处理，各组件仍只从本模块读配置。"""
    value = os.environ.get(name)
    return default if value is None or value == "" else value


# 连接串只从 .env 注入，代码里不保留带密码的默认值
MONGO_URI = env("MONGO_URI", "mongodb://localhost:27017/medical_rag")
MONGO_DB = env("MONGO_DB", "medical_rag")

QDRANT_URL = env("QDRANT_URL", "http://localhost:6333")
QDRANT_API_KEY = env("QDRANT_API_KEY", "")
# 非空时使用 qdrant-client 嵌入式模式（本机没有 Qdrant 服务时用），留空则连 QDRANT_URL
_qdrant_local = env("QDRANT_LOCAL_PATH", "").strip()
QDRANT_LOCAL_PATH = str(BASE_DIR / _qdrant_local) if _qdrant_local else ""
COLLECTION = env("COLLECTION", "med_docs")

OLLAMA_URL = env("OLLAMA_URL", "http://localhost:11434")
EMBED_MODEL = env("EMBED_MODEL", "qwen3-embedding:0.6b")
EMBED_BATCH = int(env("EMBED_BATCH", "64"))
EMBED_DIM = int(env("EMBED_DIM", "1024"))

LLM_BASE_URL = env("LLM_BASE_URL", "https://api.deepseek.com")
LLM_API_KEY = env("LLM_API_KEY", "")
LLM_MODEL = env("LLM_MODEL", "deepseek-flash")
LLM_TIMEOUT = float(env("LLM_TIMEOUT", "60"))
LLM_TEMPERATURE = float(env("LLM_TEMPERATURE", "0.2"))
EXTRACTIVE_FALLBACK = env("EXTRACTIVE_FALLBACK", "true").lower() == "true"

TOP_K = int(env("TOP_K", "5"))
SCORE_THRESHOLD = float(env("SCORE_THRESHOLD", "0.35"))
# 权威集合只有少量主题，相似度需更高才算命中，避免无关问题被“权威”劫持
AUTHORITY_SCORE_THRESHOLD = float(env("AUTHORITY_SCORE_THRESHOLD", "0.55"))
CHUNK_SIZE = int(env("CHUNK_SIZE", "320"))
CHUNK_OVERLAP = int(env("CHUNK_OVERLAP", "40"))

CORPUS_DIR = BASE_DIR / "data" / "corpus"
MARKDOWN_DIR = BASE_DIR / "data" / "markdown"
RAW_CORPUS = CORPUS_DIR / "raw_docs.jsonl"
CLEAN_CORPUS = CORPUS_DIR / "clean_docs.jsonl"
CHUNKS_FILE = CORPUS_DIR / "chunks.jsonl"
QUESTION_BANK = CORPUS_DIR / "question_bank.json"
DICT_PATH = BASE_DIR / "resource" / "dict" / "entity_dict.json"
DRUG_ALIAS_PATH = BASE_DIR / "resource" / "dict" / "drug_alias.json"
TERM_ALIAS_PATH = BASE_DIR / "resource" / "dict" / "term_alias.json"
INTERACTION_RULES_PATH = BASE_DIR / "resource" / "dict" / "interaction_rules.json"
INBOX_DIR = BASE_DIR / "data" / "inbox"
LOG_DIR = BASE_DIR / "logs"
EVIDENCE_DIR = BASE_DIR / "evidence"
WEB_DIR = BASE_DIR / "web"
MOBILE_DIR = BASE_DIR / "mobile"
BACKUP_DIR = BASE_DIR / "backup" / "packages"

KB_SYNC_ENABLED = env("KB_SYNC_ENABLED", "true").lower() == "true"
KB_SYNC_INTERVAL_MIN = int(env("KB_SYNC_INTERVAL_MIN", "10"))
BACKUP_DRY_RUN = env("BACKUP_DRY_RUN", "true").lower() == "true"
BACKUP_CRON_HOUR = int(env("BACKUP_CRON_HOUR", "2"))
BACKUP_REPO = env("BACKUP_REPO", "")

APP_HOST = env("APP_HOST", "0.0.0.0")
APP_PORT = int(env("APP_PORT", "8001"))

for _d in (CORPUS_DIR, MARKDOWN_DIR, DICT_PATH.parent, INBOX_DIR, LOG_DIR, EVIDENCE_DIR, BACKUP_DIR):
    _d.mkdir(parents=True, exist_ok=True)

KB_WATCH_INTERVAL_SEC = max(1.0, float(env("KB_WATCH_INTERVAL_SEC", "3")))
KB_REQUIRE_REVIEW = env("KB_REQUIRE_REVIEW", "true").lower() == "true"

EMBED_CONCURRENCY = max(1, int(env("EMBED_CONCURRENCY", "4")))
EMBED_TIMEOUT = float(env("EMBED_TIMEOUT", "120"))

LLM_THINKING = env("LLM_THINKING", "disabled" if LLM_BASE_URL.rstrip("/") == "https://api.deepseek.com" else "").strip()

BACKUP_WORKDIR = BASE_DIR / "backup" / "repo"

# 权威问答与旧模拟语料隔离；旧数据保留作教学训练和回滚。
KB_USE_AUTHORITY = env("KB_USE_AUTHORITY", "true").lower() == "true"
AUTHORITY_DIR = BASE_DIR / "data" / "authority"
AUTHORITY_SEEDS = BASE_DIR / "resource" / "authority" / "sources.json"
AUTHORITY_STATE = AUTHORITY_DIR / "state.json"
AUTHORITY_HOSTS = ("www.who.int", "who.int", "www.nhc.gov.cn", "www.chinacdc.cn", "www.nmpa.gov.cn")
AUTHORITY_TIMEOUT = float(env("AUTHORITY_TIMEOUT", "20"))
AUTHORITY_COLLECTION = env("AUTHORITY_COLLECTION", "med_authority_v1")

LLM_REQUIRE_SOURCE_SPANS = env("LLM_REQUIRE_SOURCE_SPANS", "true").lower() == "true"

BACKUP_IN_API = env("BACKUP_IN_API", "true").lower() == "true"
BACKUP_HEARTBEAT = LOG_DIR / "backup-heartbeat.txt"
