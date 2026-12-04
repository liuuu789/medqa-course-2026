"""入库元数据：Markdown Front Matter 解析、药品档案解析、切块 Payload 必填字段补全。

默认导入权威集合；教学模拟全量导入仍可显式运行根目录 ingest.py。
data/inbox/*.drug.json 与 *.drug.md 走药品档案解析（支持 JSON 字段或长文本正则抽取）。

Payload 必填字段：source / author / published_year / doi_or_url / section。
药品档案额外写入 drug_name / manufacturer / inventor / copyright_holder / approval_date /
indications / authoritative_source / evidence_url，缺失统一记“未收录”。
切块正文命中“发明 / 历史 / 发现”时，额外写入 origin_story（该句原文）。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

REQUIRED_PAYLOAD_FIELDS = ("source", "author", "published_year", "doi_or_url", "section")
ORIGIN_KEYWORDS = ("发明", "历史", "发现")
UNKNOWN = "未知"
MISSING = "未收录"

DRUG_PROFILE_FIELDS = ("drug_name", "manufacturer", "inventor", "copyright_holder",
                       "approval_date", "indications", "authoritative_source", "evidence_url")
# 药品卡片兜底：保证前端每张卡都有说明书属性与厂商可展示
DRUG_MANUAL_SOURCE = "国家药监局公开说明书 / 权威药典"
DRUG_MANUFACTURER_FALLBACK = "通用名药品（详见说明书）"
DRUG_DESCRIPTION_FALLBACK = "详见药品说明书"
DRUG_FIELD_LABELS = {
    "drug_name": "药品名称", "manufacturer": "生产厂商", "inventor": "发明人",
    "copyright_holder": "专利权人", "approval_date": "批准上市时间",
    "indications": "适应症", "authoritative_source": "权威数据源", "evidence_url": "原文链接",
}

_FRONT_MATTER_FENCE = re.compile(r"^---\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
_YEAR = re.compile(r"(?:19|20)\d{2}")

# JSON/Front Matter 字段别名（英文键统一小写，中文键原样）
_FIELD_ALIASES = {
    "drug_name": ("drug_name", "药品名称", "通用名", "药物名称", "药名"),
    "manufacturer": ("manufacturer", "生产厂商", "生产企业", "生产厂家", "厂商", "制造商", "上市许可持有人"),
    "inventor": ("inventor", "发明人", "发明者", "发现者", "研发者"),
    "copyright_holder": ("copyright_holder", "专利权人", "专利持有人", "版权方", "著作权人"),
    "approval_date": ("approval_date", "批准上市时间", "批准上市日期", "上市时间", "上市日期", "获批时间"),
    "indications": ("indications", "适应症", "适应证", "用于治疗", "功能主治", "主治"),
    "authoritative_source": ("authoritative_source", "权威数据源", "权威来源", "数据来源", "来源机构"),
    "evidence_url": ("evidence_url", "原文链接", "证据链接", "来源链接", "官方链接", "url", "doi"),
}

# 长文本规则抽取：字段名 + 冒号/空格 + 值，截到下一个标点或换行
_FIELD_PATTERNS = {
    "drug_name": [re.compile(r"(?:药品名称|通用名|药物名称|商品名)[：:]\s*([^\n；;，,。|]{2,40})")],
    "manufacturer": [re.compile(r"(?:生产厂商|生产企业|生产厂家|厂商|制造商|上市许可持有人)[：:]\s*([^\n；;，,。|]{2,60})")],
    "inventor": [re.compile(r"(?:发明人|发明者|发现者|研发者)[：:]\s*([^\n；;，,。|]{2,80})")],
    "copyright_holder": [re.compile(r"(?:专利权人|专利持有人|版权方|著作权人)[：:]\s*([^\n；;，,。|]{2,60})")],
    "approval_date": [re.compile(r"(?:批准上市(?:时间|日期)?|上市(?:时间|日期)|获批(?:时间|日期)|批准日期)[：:]\s*"
                                 r"((?:1[89]|20)\d{2}(?:[-年./]\d{1,2})?(?:[-月./]\d{1,2})?日?)")],
    "indications": [re.compile(r"(?:适应症|适应证|用于治疗|功能主治|主治)[：:]\s*([^\n。]{2,120})")],
    "authoritative_source": [re.compile(r"(?:权威数据源|权威来源|数据来源|来源机构)[：:]\s*([^\n；;，,。|]{2,60})")],
    "evidence_url": [re.compile(r"(?:原文链接|证据链接|来源链接|官方链接|URL|DOI)[：:]\s*"
                                r"(https?://[^\s，。；;）)\"']+|10\.\d{4,9}/[^\s，。；;）)\"']+)", re.I)],
}


def _clean_value(value, limit: int = 120) -> str:
    text = str(value or "").replace("\u3000", " ").strip().strip("\"'“”‘’")
    text = re.sub(r"^[-*•\s]+", "", text)
    lines = re.sub(r"\s+", " ", text).splitlines()
    text = (lines[0] if lines else "").strip(" -—:：")
    return text[:limit].strip()


def extract_drug_fields(text: str = "", meta: dict | None = None) -> dict:
    """优先取结构化键，其次按中文/英文规则从长文本抽取；缺失统一写“未收录”。"""
    meta = {str(k).strip().lower(): v for k, v in (meta or {}).items()}
    fields = {}
    for field in DRUG_PROFILE_FIELDS:
        value = next((meta[alias] for alias in _FIELD_ALIASES[field] if meta.get(alias) not in (None, "")), "")
        if not _clean_value(value):
            for pattern in _FIELD_PATTERNS[field]:
                match = pattern.search(text or "")
                if match:
                    value = match.group(1)
                    break
        fields[field] = _clean_value(value) or MISSING
    if fields["evidence_url"] == MISSING:
        match = re.search(r"https?://[^\s，。；;）)\"']+", text or "")
        if match:
            fields["evidence_url"] = match.group(0)
    # 缺字段自动补：openFDA → 中国医药信息查询平台 → 默认值（见药品包装 / 研发团队 / 详见说明书）
    if fields.get("drug_name") not in (None, "", MISSING):
        try:
            from rag.drug_metadata import fetch_drug_metadata
            auto = fetch_drug_metadata(fields["drug_name"])
            for key in ("manufacturer", "inventor", "launch_date"):
                if fields.get(key) == MISSING:
                    fields[key] = auto[key]
        except Exception:  # noqa: BLE001
            pass
    return fields


def drug_profile_chunks(fields: dict, path: Path, suffix: str = "") -> list[dict]:
    """单品药品档案 → 一条结构化切块，字段全部进 payload。"""
    path = Path(path)
    fields = dict(fields)
    if fields.get("drug_name") in (None, "", MISSING):
        fields["drug_name"] = _clean_value(path.name.split(".")[0]) or MISSING
    profile = "；".join(f"{DRUG_FIELD_LABELS[key]}：{fields[key]}" for key in DRUG_PROFILE_FIELDS)
    title = fields["drug_name"]
    text = f"{title}｜药品档案｜{profile}"
    doc_id = hashlib.sha256(f"{path}|{suffix}".encode("utf-8")).hexdigest()[:32]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    # 厂家缺失保留空值，由检索期外部接口动态补全，绝不写死“通用名药品”这类假数据
    if fields.get("manufacturer") in (None, "", MISSING):
        fields["manufacturer"] = ""
    if fields.get("description") in (None, "", MISSING):
        fields["description"] = DRUG_DESCRIPTION_FALLBACK
    if fields.get("manual_source") in (None, "", MISSING):
        fields["manual_source"] = DRUG_MANUAL_SOURCE
    chunk = {
        "chunk_id": digest[:32],
        "doc_id": doc_id,
        "text": text,
        "section": "药品档案",
        "title": title,
        "source": fields["authoritative_source"],
        "url": "" if fields["evidence_url"] == MISSING else fields["evidence_url"],
        "date": "" if fields["approval_date"] == MISSING else fields["approval_date"],
        "entities": [title],
        "content_hash": digest[:16],
        **payload_metadata(source=fields["authoritative_source"], author=fields["inventor"],
                           published=fields["approval_date"],
                           url="" if fields["evidence_url"] == MISSING else fields["evidence_url"],
                           section="药品档案", text=text),
        **fields,
    }
    return [chunk]


def inbox_drug_chunks(inbox_dir: Path) -> tuple[list[dict], int]:
    """扫描 data/inbox 的 *.drug.json 与 *.drug.md，返回 (切块, 文档数)。"""
    inbox_dir = Path(inbox_dir)
    chunks: list[dict] = []
    docs = 0
    for path in sorted(inbox_dir.glob("*.drug.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        records = data.get("drugs") if isinstance(data, dict) and isinstance(data.get("drugs"), list) else [data]
        for index, item in enumerate(records):
            if isinstance(item, dict):
                item_chunks = drug_profile_chunks(extract_drug_fields("", item), path, str(index))
                # 多个权威原文链接（爬虫来源）透传到 payload，供前端逐链跳转
                extra_urls = [str(u) for u in (item.get("source_urls") or []) if str(u).startswith("http")]
                if extra_urls:
                    for chunk in item_chunks:
                        chunk["source_urls"] = extra_urls
                chunks.extend(item_chunks)
        docs += 1
    for path in sorted(inbox_dir.glob("*.drug.md")):
        meta, body = split_front_matter(path.read_text(encoding="utf-8-sig"))
        chunks.extend(drug_profile_chunks(extract_drug_fields(body, meta), path))
        docs += 1
    return chunks, docs


def normalize_year(value) -> str:
    """发表时间归一成四位年份；无法识别时按约定填“未知”。"""
    match = _YEAR.search(str(value or ""))
    return match.group(0) if match else UNKNOWN


def split_front_matter(text: str) -> tuple[dict, str]:
    """解析 Markdown 顶部 YAML Front Matter（仅 key: value 形式），返回 (元数据, 正文)。"""
    lines = text.splitlines()
    if not lines or not _FRONT_MATTER_FENCE.match(lines[0]):
        return {}, text
    for index in range(1, len(lines)):
        if _FRONT_MATTER_FENCE.match(lines[index]):
            meta = {}
            for line in lines[1:index]:
                key, sep, value = line.partition(":")
                if sep and key.strip():
                    meta[key.strip().lower()] = value.strip().strip("\"'")
            return meta, "\n".join(lines[index + 1:])
    return {}, text


def extract_origin_story(text: str) -> str:
    """取第一条含“发明/历史/发现”的句子；没有则返回空串（去掉“名称｜章节｜”前缀）。"""
    for sentence in _SENTENCE.findall(text or ""):
        sentence = re.sub(r"^(?:[^｜\n]*｜)+", "", sentence.strip()).strip()
        if sentence and any(word in sentence for word in ORIGIN_KEYWORDS):
            return sentence
    return ""


def payload_metadata(source="", author="", published="", url="", section="", text="") -> dict:
    """构造必填元数据；作者/年份/章节缺失时填“未知”，origin_story 仅在命中关键词时写入。"""
    metadata = {
        "source": str(source or "").strip() or UNKNOWN,
        "author": str(author or "").strip() or UNKNOWN,
        "published_year": normalize_year(published),
        "doi_or_url": str(url or "").strip(),
        "section": str(section or "").strip() or UNKNOWN,
    }
    story = extract_origin_story(text)
    if story:
        metadata["origin_story"] = story
    return metadata


def enrich_chunk(chunk: dict) -> dict:
    """保证切块带齐必填元数据；旧切块按 source/date/url/section 回填，可直接续建向量。"""
    metadata = payload_metadata(
        source=chunk.get("source"),
        author=chunk.get("author"),
        published=chunk.get("published_year") or chunk.get("published_at") or chunk.get("date"),
        url=chunk.get("doi_or_url") or chunk.get("url"),
        section=chunk.get("section"),
        text=chunk.get("text"),
    )
    return {**chunk, **metadata}


def markdown_chunks(path: Path) -> list[dict]:
    """Markdown → 切块：Front Matter 取来源/作者/年份/链接，一二级标题作为章节名。"""
    path = Path(path)
    meta, body = split_front_matter(path.read_text(encoding="utf-8-sig"))
    title = str(meta.get("title", "")).strip()
    source = meta.get("source", "")
    author = meta.get("author", "")
    published = meta.get("published_year") or meta.get("published") or meta.get("date") or ""
    url = meta.get("doi_or_url") or meta.get("url") or meta.get("doi") or ""

    sections: list[tuple[str, list[str]]] = []
    current, buffer = "", []
    for line in body.splitlines():
        heading = _HEADING.match(line.strip())
        if heading and len(heading.group(1)) <= 2:
            name = heading.group(2).strip()
            # 首个一级标题作为文档标题，其余一二级标题开启新章节
            if len(heading.group(1)) == 1 and not title and not sections and not any(x.strip() for x in buffer):
                title = name
                continue
            if current or any(x.strip() for x in buffer):
                sections.append((current, buffer))
            current, buffer = name, []
        else:
            buffer.append(line)
    if current or any(x.strip() for x in buffer):
        sections.append((current, buffer))
    if not sections:
        sections = [(str(meta.get("section", "")).strip(), body.splitlines())]

    title = title or str(meta.get("title", "")).strip() or path.stem
    doc_id = hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:32]
    chunks = []
    for section, lines in sections:
        content = re.sub(r"\s+", " ", " ".join(lines)).strip()
        if not content:
            continue
        section = section or str(meta.get("section", "")).strip() or "正文"
        text = f"{title}｜{section}｜{content}"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        chunk = {
            "chunk_id": digest[:32],
            "doc_id": doc_id,
            "text": text,
            "section": section,
            "title": title,
            "source": source,
            "url": url,
            "date": published,
            "entities": [title],
            "content_hash": digest[:16],
        }
        chunk.update(payload_metadata(source=source, author=author, published=published,
                                      url=url, section=section, text=text))
        chunks.append(chunk)
    return chunks


if __name__ == "__main__":
    import json
    from config import KB_USE_AUTHORITY
    if KB_USE_AUTHORITY:
        from kb.authority import ingest
        print(json.dumps(ingest(), ensure_ascii=False, indent=2))
    else:
        from runpy import run_module
        run_module("ingest", run_name="__main__")
