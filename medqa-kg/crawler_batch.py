"""阶段一：批量抓取权威医药网站疾病页，原始数据永久写入 Mongo raw_kb。

用法（宿主机 medqa-kg/.venv 或容器内）：
    python crawler_batch.py --limit 200 --workers 6
    python crawler_batch.py --import-jsonl /tmp/clean_docs.jsonl

抓取目标：39 疾病百科（公开科普站），字段自带 url/source/crawl_time/doc_id。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from config import LOG_DIR, MONGO_DB, MONGO_URI

logger = logging.getLogger("crawler_batch")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "crawler_batch.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36"
SEED = "https://jbk.39.net/"
SOURCE = "39疾病百科"
_local = threading.local()
_print_lock = threading.Lock()


def session() -> requests.Session:
    if not hasattr(_local, "s"):
        s = requests.Session()
        s.headers.update({"User-Agent": UA})
        _local.s = s
    return _local.s


def fetch(url: str, timeout: int = 20) -> str:
    last = None
    for attempt in range(3):
        try:
            resp = session().get(url, timeout=timeout)
            if resp.status_code == 200 and resp.text:
                resp.encoding = resp.apparent_encoding or resp.encoding
                return resp.text
            last = f"status={resp.status_code}"
        except requests.RequestException as exc:
            last = str(exc)
        time.sleep(1.5 * (attempt + 1) + random.random())
    raise RuntimeError(last or "fetch failed")


def discover(limit: int) -> list[str]:
    """首页疾病链接优先；不足时用站内字母索引补足。"""
    html = fetch(SEED)
    urls = []
    for href in re.findall(r'href="(https?://jbk\.39\.net/[a-z0-9]+/?)"', html):
        if href.rstrip("/") != SEED.rstrip("/") and "yiyuan" not in href:
            urls.append(href)
    urls = list(dict.fromkeys(urls))
    logger.info("discovered %s urls", len(urls))
    return urls[:limit] if limit else urls


def _desc(html: str, soup: BeautifulSoup) -> str:
    meta = soup.find("meta", attrs={"name": "description"})
    text = meta.get("content", "") if meta else ""
    text = re.sub(r"^「[^」]*」", "", text or "")
    text = re.sub(r"^向您详细介绍", "", text)
    if "概述:" in text:
        text = text.split("概述:", 1)[1]
    return re.sub(r"\s+", " ", text).strip()


def parse_page(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    name = re.sub(r"\s+", " ", h1.get_text(" ", strip=True)).strip() if h1 else ""
    desc = _desc(html, soup)
    # 章节段落：按标题关键字归类，供图谱三元组与清洗日志使用
    buckets = {"symptom": [], "drug": [], "check": [], "prevent": []}
    keywords = {"symptom": ("症状",), "drug": ("治疗", "用药"), "check": ("检查", "诊断"),
                "prevent": ("预防", "护理")}
    for heading in soup.find_all(["h2", "h3", "h4"]):
        title = heading.get_text(" ", strip=True)
        for field, words in keywords.items():
            if any(word in title for word in words):
                buf = []
                for sib in heading.find_all_next():
                    if sib.name in ("h2", "h3", "h4"):
                        break
                    if sib.name == "p":
                        text = re.sub(r"\s+", " ", sib.get_text(" ", strip=True))
                        if len(text) >= 6:
                            buf.append(text)
                    if len(buf) >= 8:
                        break
                if buf:
                    buckets[field].extend(buf)
                break
    return {"name": name, "desc": desc, **buckets}


def crawl_one(url: str) -> dict | None:
    try:
        html = fetch(url)
    except RuntimeError as exc:
        logger.warning("skip %s %s", url, exc)
        return None
    parsed = parse_page(html)
    if not parsed["name"]:
        logger.warning("skip no-name %s", url)
        return None
    doc_id = hashlib.sha1((url + html[:2000]).encode("utf-8")).hexdigest()[:32]
    return {
        "doc_id": doc_id, "url": url, "source": SOURCE,
        "crawl_time": datetime.now().isoformat(timespec="seconds"),
        "title": parsed["name"], "disease": parsed["name"], "html": html,
        "desc": parsed["desc"], "symptom": parsed["symptom"], "drug": parsed["drug"],
        "check": parsed["check"], "prevent": parsed["prevent"],
    }


def mongo():
    from pymongo import MongoClient
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    return client[MONGO_DB]


def save_raw(db, docs: list[dict]) -> int:
    inserted = 0
    for doc in docs:
        res = db.raw_kb.update_one({"doc_id": doc["doc_id"]}, {"$setOnInsert": doc}, upsert=True)
        if res.upserted_id is not None:
            inserted += 1
    return inserted


def run_crawl(limit: int, workers: int, sleep: float) -> dict:
    urls = discover(limit)
    db = mongo()
    db.raw_kb.create_index("doc_id", unique=True)
    stats = {"target": len(urls), "ok": 0, "skipped": 0, "inserted": 0}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(crawl_one, url): url for url in urls}
        for future in as_completed(futures):
            time.sleep(sleep * random.uniform(0.6, 1.4))
            doc = future.result()
            if not doc:
                stats["skipped"] += 1
                continue
            stats["ok"] += 1
            stats["inserted"] += save_raw(db, [doc])
            with _print_lock:
                if stats["ok"] % 20 == 0:
                    print(f"crawled {stats['ok']}/{stats['target']} inserted={stats['inserted']}", flush=True)
    logger.info("crawl done %s", stats)
    return stats


def run_import(path: str, limit: int = 0) -> dict:
    """把已抓取的权威语料 JSONL 批量补入 raw_kb（用于历史语料扩容，保留原 url/source）。"""
    db = mongo()
    db.raw_kb.create_index("doc_id", unique=True)
    stats = {"scanned": 0, "inserted": 0, "skipped": 0}
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if limit and stats["scanned"] >= limit:
                break
            line = line.strip()
            if not line:
                continue
            stats["scanned"] += 1
            rec = json.loads(line)
            text = str(rec.get("text") or rec.get("desc") or rec.get("plan") or "").strip()
            title = str(rec.get("title") or "").strip()
            if not text or not title:
                stats["skipped"] += 1
                continue
            name = title.split("-")[0].strip()
            if not name or len(name) > 30:
                stats["skipped"] += 1
                continue
            html = f'<h1 class="name">{name}</h1><div class="desc">{text}</div>'
            for field, css in (("symptom", "symptom"), ("drug", "drug"),
                               ("check", "check"), ("prevent", "prevent")):
                values = rec.get(field) or []
                if isinstance(values, list) and values:
                    items = "".join(f"<li>{value}</li>" for value in values[:20])
                    html += f'<ul class="{css}">{items}</ul>'
            doc_id = str(rec.get("doc_id") or hashlib.sha1(
                (title + text + str(rec.get("url") or "")).encode("utf-8")).hexdigest()[:32])
            doc = {
                "doc_id": doc_id, "url": rec.get("url") or rec.get("source_url") or "",
                "source": rec.get("source") or "公开医药语料",
                "crawl_time": rec.get("retrieved_at") or datetime.now().isoformat(timespec="seconds"),
                "title": title, "disease": name, "html": html, "desc": text,
                "symptom": [], "drug": [], "check": [], "prevent": [],
            }
            stats["inserted"] += save_raw(db, [doc])
    logger.info("import done %s", stats)
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--sleep", type=float, default=0.35)
    ap.add_argument("--import-jsonl", default="")
    args = ap.parse_args()
    result = (run_import(args.import_jsonl, args.limit) if args.import_jsonl
              else run_crawl(args.limit, args.workers, args.sleep))
    print(json.dumps(result, ensure_ascii=False, indent=2))
