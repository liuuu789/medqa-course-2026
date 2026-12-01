"""方案 A 配置中心：所有模块只从这里读取连接串、路径与阈值。"""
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


# 连接串与密码只从 .env 注入，代码里不保留带密码的默认值
MONGO_URI = env("MONGO_URI", "mongodb://localhost:27017/medical")
MONGO_DB = env("MONGO_DB", "medical")

NEO4J_URI = env("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = env("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = env("NEO4J_PASSWORD", "")

MODEL_PATH = BASE_DIR / env("MODEL_PATH", "./models/medical_ner_cls/best_model.pt")
INTENT_MODEL_PATH = BASE_DIR / env("INTENT_MODEL_PATH", "./models/medical_ner_cls/intent_model.pt")
DICT_PATH = BASE_DIR / env("DICT_PATH", "./resource/dict/entity_dict.json")
DRUG_ALIAS_PATH = BASE_DIR / env("DRUG_ALIAS_PATH", "./resource/dict/drug_alias.json")
TERM_ALIAS_PATH = BASE_DIR / env("TERM_ALIAS_PATH", "./resource/dict/term_alias.json")
INTERACTION_RULES_PATH = BASE_DIR / env("INTERACTION_RULES_PATH", "./resource/dict/interaction_rules.json")
VOCAB_PATH = BASE_DIR / env("VOCAB_PATH", "./models/medical_ner_cls/vocab.json")
TAG_PATH = BASE_DIR / env("TAG_PATH", "./models/medical_ner_cls/tags.json")
INTENT_VOCAB_PATH = BASE_DIR / env("INTENT_VOCAB_PATH", "./models/medical_ner_cls/intent_vocab.json")

CORPUS_DIR = BASE_DIR / "data" / "corpus"
RAW_CORPUS = CORPUS_DIR / "raw_docs.jsonl"
CLEAN_CORPUS = CORPUS_DIR / "clean_docs.jsonl"
TRIPLES_FILE = CORPUS_DIR / "triples.jsonl"
QUESTION_BANK = CORPUS_DIR / "question_bank.json"
ASSETS_DIR = BASE_DIR / "resource" / "dict"
INBOX_DIR = BASE_DIR / "data" / "inbox"
LOG_DIR = BASE_DIR / "logs"
EVIDENCE_DIR = BASE_DIR / "evidence"
WEB_DIR = BASE_DIR / "web"
MOBILE_DIR = BASE_DIR / "mobile"
MODEL_DIR = BASE_DIR / env("MODEL_DIR", "./models/medical_ner_cls")

CONF_THRESHOLD = float(env("CONF_THRESHOLD", "0.75"))
NER_CONF_TARGET = float(env("NER_CONF_TARGET", "0.94"))
INTENT_CONF_TARGET = float(env("INTENT_CONF_TARGET", "0.96"))
MAX_SEQ_LEN = int(env("MAX_SEQ_LEN", "32"))
INTENT_MAX_LEN = int(env("INTENT_MAX_LEN", "20"))
TRAIN_EPOCHS = int(env("TRAIN_EPOCHS", "20"))
TRAIN_BATCH = int(env("TRAIN_BATCH", "32"))
TRAIN_LR = float(env("TRAIN_LR", "0.001"))
TRAIN_MAX_SAMPLES = int(env("TRAIN_MAX_SAMPLES", "6000"))
INGEST_LIMIT = int(env("INGEST_LIMIT", "0"))

KB_SYNC_INTERVAL_MIN = int(env("KB_SYNC_INTERVAL_MIN", "10"))
KB_REQUIRE_REVIEW = env("KB_REQUIRE_REVIEW", "true").lower() == "true"
KB_SYNC_ENABLED = env("KB_SYNC_ENABLED", "true").lower() == "true"

BACKUP_CRON_HOUR = int(env("BACKUP_CRON_HOUR", "2"))
BACKUP_DRY_RUN = env("BACKUP_DRY_RUN", "true").lower() == "true"
BACKUP_REPO = env("BACKUP_REPO", "")
BACKUP_DIR = BASE_DIR / "backup" / "packages"
BACKUP_WORKDIR = BASE_DIR / "backup" / "repo"

APP_HOST = env("APP_HOST", "0.0.0.0")
APP_PORT = int(env("APP_PORT", "8000"))

for _d in (CORPUS_DIR, ASSETS_DIR, INBOX_DIR, LOG_DIR, EVIDENCE_DIR, MODEL_DIR, BACKUP_DIR, BACKUP_WORKDIR):
    _d.mkdir(parents=True, exist_ok=True)

KB_WATCH_INTERVAL_SEC = max(1.0, float(env("KB_WATCH_INTERVAL_SEC", "3")))

RUNTIME_TORCH_THREADS = max(1, int(env("RUNTIME_TORCH_THREADS", "2")))

SKIP_TRAIN = env("SKIP_TRAIN", "false").lower() == "true"

# 权威问答与旧模拟语料隔离；旧数据保留作教学训练和回滚。
KB_USE_AUTHORITY = env("KB_USE_AUTHORITY", "true").lower() == "true"
AUTHORITY_DIR = BASE_DIR / "data" / "authority"
AUTHORITY_SEEDS = BASE_DIR / "resource" / "authority" / "sources.json"
AUTHORITY_STATE = AUTHORITY_DIR / "state.json"
AUTHORITY_HOSTS = ("www.who.int", "who.int", "www.nhc.gov.cn", "www.chinacdc.cn", "www.nmpa.gov.cn")
AUTHORITY_TIMEOUT = float(env("AUTHORITY_TIMEOUT", "20"))
AUTHORITY_COLLECTION = env("AUTHORITY_COLLECTION", "med_authority_v1")

BACKUP_IN_API = env("BACKUP_IN_API", "true").lower() == "true"
BACKUP_HEARTBEAT = LOG_DIR / "backup-heartbeat.txt"
