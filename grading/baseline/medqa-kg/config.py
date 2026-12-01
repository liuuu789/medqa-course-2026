"""方案 A 配置中心：所有模块只从这里读取连接串、路径与阈值。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MONGO_URI = os.getenv("MONGO_URI", "mongodb://medical:medical_dev_pwd@localhost:27017/medical?authSource=admin")
MONGO_DB = os.getenv("MONGO_DB", "medical")

NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "medical_dev_pwd")

MODEL_PATH = BASE_DIR / os.getenv("MODEL_PATH", "./models/medical_ner_cls/best_model.pt")
INTENT_MODEL_PATH = BASE_DIR / os.getenv("INTENT_MODEL_PATH", "./models/medical_ner_cls/intent_model.pt")
DICT_PATH = BASE_DIR / os.getenv("DICT_PATH", "./resource/dict/entity_dict.json")
VOCAB_PATH = BASE_DIR / os.getenv("VOCAB_PATH", "./models/medical_ner_cls/vocab.json")
TAG_PATH = BASE_DIR / os.getenv("TAG_PATH", "./models/medical_ner_cls/tags.json")
INTENT_VOCAB_PATH = BASE_DIR / os.getenv("INTENT_VOCAB_PATH", "./models/medical_ner_cls/intent_vocab.json")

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
MODEL_DIR = BASE_DIR / "models" / "medical_ner_cls"

CONF_THRESHOLD = float(os.getenv("CONF_THRESHOLD", "0.75"))
NER_CONF_TARGET = float(os.getenv("NER_CONF_TARGET", "0.94"))
INTENT_CONF_TARGET = float(os.getenv("INTENT_CONF_TARGET", "0.96"))
MAX_SEQ_LEN = int(os.getenv("MAX_SEQ_LEN", "32"))
INTENT_MAX_LEN = int(os.getenv("INTENT_MAX_LEN", "20"))
TRAIN_EPOCHS = int(os.getenv("TRAIN_EPOCHS", "20"))
TRAIN_BATCH = int(os.getenv("TRAIN_BATCH", "32"))
TRAIN_LR = float(os.getenv("TRAIN_LR", "0.001"))
TRAIN_MAX_SAMPLES = int(os.getenv("TRAIN_MAX_SAMPLES", "6000"))
INGEST_LIMIT = int(os.getenv("INGEST_LIMIT", "0"))

KB_SYNC_INTERVAL_MIN = int(os.getenv("KB_SYNC_INTERVAL_MIN", "10"))
KB_REQUIRE_REVIEW = os.getenv("KB_REQUIRE_REVIEW", "false").lower() == "true"
KB_SYNC_ENABLED = os.getenv("KB_SYNC_ENABLED", "true").lower() == "true"

BACKUP_CRON_HOUR = int(os.getenv("BACKUP_CRON_HOUR", "2"))
BACKUP_DRY_RUN = os.getenv("BACKUP_DRY_RUN", "true").lower() == "true"
BACKUP_REPO = os.getenv("BACKUP_REPO", "")
BACKUP_DIR = BASE_DIR / "backup" / "packages"
BACKUP_WORKDIR = BASE_DIR / "backup" / "repo"

APP_HOST = os.getenv("APP_HOST", "0.0.0.0")
APP_PORT = int(os.getenv("APP_PORT", "8000"))

for _d in (CORPUS_DIR, ASSETS_DIR, INBOX_DIR, LOG_DIR, EVIDENCE_DIR, MODEL_DIR, BACKUP_DIR, BACKUP_WORKDIR):
    _d.mkdir(parents=True, exist_ok=True)
