"""采集与解析：requests 抓取 + BeautifulSoup 字段抽取。"""
from __future__ import annotations

import logging
import re
from typing import Iterable

import requests
from bs4 import BeautifulSoup

from config import LOG_DIR

logger = logging.getLogger("crawler")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "crawler.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MedQA-KG/1.0; +https://corpus.med.local)"}


def fetch_html(url: str, timeout: int = 10) -> str | None:
    """请求网页：带 UA、超时、状态码与异常处理，编码探测避免乱码。"""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        if resp.status_code != 200:
            logger.warning("status=%s url=%s", resp.status_code, url)
            return None
        resp.encoding = resp.apparent_encoding or resp.encoding
        return resp.text
    except requests.RequestException as exc:
        logger.warning("fetch failed url=%s err=%s", url, exc)
        return None


def _text(node) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def parse_list(nodes: Iterable) -> list[str]:
    items = []
    for node in nodes or []:
        txt = _text(node)
        if txt:
            items.append(txt)
    return items


def parse_disease_page(html: str) -> dict:
    """从疾病/药品页面抽取六字段及其扩展字段。"""
    soup = BeautifulSoup(html or "", "html.parser")
    record = {
        "name": _text(soup.select_one("h1.name")),
        "dept": _text(soup.select_one(".dept")),
        "desc": _text(soup.select_one(".desc")),
        "symptom": parse_list(soup.select(".symptom li")),
        "drug": parse_list(soup.select(".drug li")),
        "check": parse_list(soup.select(".check li")),
        "prevent": parse_list(soup.select(".prevent li")),
        "complication": parse_list(soup.select(".complication li")),
        "followup": parse_list(soup.select(".followup li")),
        "plan": _text(soup.select_one(".plan")),
        "cycle": _text(soup.select_one(".cycle")),
        "interaction": _text(soup.select_one(".interaction")),
        "population": _text(soup.select_one(".population")),
        "diet": _text(soup.select_one(".diet")),
        "section": _text(soup.select_one(".section")),
    }
    return record
