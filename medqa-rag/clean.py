"""数据清洗：去 HTML、去空值、去重复、统一字段，同时保护医学语义。

医学语义保护：否定（不/无/未见）、时间（每日/饭后）、禁忌（禁用/慎用）、剂量（mg/g/片）
只做格式归一，不做内容删除；清洗结果额外记录 semantic_flags 供抽样复核。
"""
from __future__ import annotations

import html as html_lib
import re
from typing import Iterable

from parser import parse_disease_page

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"[\s\u3000]+")
NOISE_RE = re.compile(r"\?{2,}")
ENTITY_RE = re.compile(r"&[a-zA-Z]+;|&#\d+;")
LIST_SPLIT_RE = re.compile(r"[,、，;；\s]+")

SEMANTIC_PATTERNS = {
    "negation": re.compile(r"不|无|未见|无需|避免"),
    "time": re.compile(r"每日|每天|饭后|饭前|睡前|每周|小时|分钟|疗程"),
    "taboo": re.compile(r"禁用|慎用|禁忌|过敏"),
    "dosage": re.compile(r"\d+(?:\.\d+)?\s*(?:mg|g|ml|mL|片|粒|袋|次)"),
}


def clean_text(text) -> str:
    """None 保护 → 去标签 → 反转义 → 去乱码 → 空白归一 → strip。"""
    if text is None:
        return ""
    text = str(text)
    text = html_lib.unescape(text)
    text = ENTITY_RE.sub(" ", text)
    text = TAG_RE.sub(" ", text)
    text = NOISE_RE.sub(" ", text)
    text = SPACE_RE.sub(" ", text)
    return text.strip()


def normalize_list(value) -> list[str]:
    """字符串或列表统一成有序、无空值、无重复的标准列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = LIST_SPLIT_RE.split(value)
    elif isinstance(value, Iterable):
        items = list(value)
    else:
        items = [value]
    cleaned = [clean_text(x) for x in items]
    cleaned = [x for x in cleaned if x]
    seen, out = set(), []
    for item in cleaned:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def semantic_flags(text: str) -> dict:
    return {name: bool(pattern.search(text or "")) for name, pattern in SEMANTIC_PATTERNS.items()}


def clean_record(parsed: dict, meta: dict) -> dict:
    """清洗记录：保留原始来源字段，输出结构化、可迭代的 clean record。"""
    desc = clean_text(parsed.get("desc"))
    plan = clean_text(parsed.get("plan"))
    cycle = clean_text(parsed.get("cycle"))
    interaction = clean_text(parsed.get("interaction"))
    population = clean_text(parsed.get("population"))
    diet = clean_text(parsed.get("diet"))
    record = {
        "doc_id": meta.get("doc_id", ""),
        "url": meta.get("url", ""),
        "source": meta.get("source", ""),
        "date": meta.get("date", ""),
        "title": clean_text(meta.get("title")),
        "section": clean_text(parsed.get("section")) or meta.get("section", ""),
        "name": clean_text(parsed.get("name")) or meta.get("disease", ""),
        "dept": clean_text(parsed.get("dept")) or meta.get("dept", ""),
        "desc": desc,
        "symptom": normalize_list(parsed.get("symptom")),
        "drug": normalize_list(parsed.get("drug")),
        "check": normalize_list(parsed.get("check")),
        "prevent": normalize_list(parsed.get("prevent")),
        "complication": normalize_list(parsed.get("complication")),
        "followup": normalize_list(parsed.get("followup")),
        "plan": plan,
        "cycle": cycle,
        "interaction": interaction,
        "population": population,
        "diet": diet,
        "risk_level": meta.get("risk_level", "低"),
        "semantic_flags": semantic_flags(" ".join([desc, plan, cycle, interaction, population, diet])),
    }
    return record


def clean_document(raw_doc: dict) -> dict:
    parsed = parse_disease_page(raw_doc.get("html", ""))
    record = clean_record(parsed, raw_doc)
    return record
