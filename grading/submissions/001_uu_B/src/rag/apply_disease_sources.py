"""给 Qdrant 存量证据补「可跳转的具体病种页面」来源。

- 病名从 payload.title 的「病名-章节」前缀取（payload 没有 name 字段）。
- 命中病种详情页表时，sources 改为详情页 + 疾控科普；原有真实文章 URL 不覆盖。
- 不改 is_teaching：教学语料仍然是教学语料，只补“该病权威资料”入口。
"""
from __future__ import annotations

import json

from config import COLLECTION, DICT_PATH, DRUG_ALIAS_PATH
from rag.source_whitelist import CDC_TOPIC, disease_detail, disease_sources
from rag.store import qdrant

DAYI = "dayi.org.cn"
_DICT = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
_DRUG_ALIAS = (json.loads(DRUG_ALIAS_PATH.read_text(encoding="utf-8"))
               if DRUG_ALIAS_PATH.exists() else {})


def _is_drug(name: str) -> bool:
    """药品卡不能挂病种/疾控链接，只保留药品自身的权威文章。"""
    entry = _DICT.get(name)
    return (isinstance(entry, dict) and entry.get("type") == "Drug") \
        or name in _DRUG_ALIAS or "（" in name


def _dayi_like(url: str) -> bool:
    """空链接或 dayi 搜索页/主页，才允许替换成详情页。"""
    text = str(url or "")
    if not text.startswith("http"):
        return True
    if DAYI not in text:
        return False
    return "/search" in text or text.rstrip("/") in ("https://www.dayi.org.cn",
                                                     "https://m.dayi.org.cn")


def main() -> int:
    client = qdrant()
    offset = None
    detail = search = skipped = 0
    while True:
        points, offset = client.scroll(COLLECTION, limit=512, offset=offset,
                                       with_payload=["title", "section", "sources", "source_name",
                                                     "source_url", "url", "evidence_url"])
        for point in points:
            payload = point.payload or {}
            disease = str(payload.get("title") or "").partition("-")[0].strip()
            if not disease or "·" in disease:
                skipped += 1
                continue
            section = str(payload.get("section") or "")
            # 只把「药品档案」当药品卡；“药品专题·…”是病种的用药章节，仍按病种处理
            if _is_drug(disease) or section.startswith("药品档案"):
                # 修掉此前误挂的病种/疾控来源：只保留药品自身的真实文章链接
                url = str(payload.get("url") or payload.get("source_url") or "")
                if url.startswith("http") and "/search?" not in url:
                    label = (payload.get("source_name") or payload.get("source")
                             or "权威来源")
                    client.set_payload(COLLECTION, payload={"sources": [{"name": label, "url": url}]},
                                       points=[point.id], wait=False)
                else:
                    current = ((payload.get("sources") or [{}])[0].get("url") or "")
                    if "/search?" in current:
                        client.set_payload(COLLECTION, payload={"sources": []},
                                           points=[point.id], wait=False)
                skipped += 1
                continue
            url = disease_detail(disease)
            existing = payload.get("sources") or []
            if not url and existing:
                skipped += 1
                continue
            sources = disease_sources(disease)
            update = {"sources": sources}
            for key in ("source_url", "url", "evidence_url"):
                if _dayi_like(payload.get(key)):
                    update[key] = sources[0]["url"]
            if not payload.get("source_name"):
                update["source_name"] = sources[0]["name"]
            client.set_payload(COLLECTION, payload=update, points=[point.id], wait=False)
            if url:
                detail += 1
            else:
                search += 1
        if offset is None:
            break
    print(f"detail={detail} search_fallback={search} skipped={skipped}")
    print(f"cdc={CDC_TOPIC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
