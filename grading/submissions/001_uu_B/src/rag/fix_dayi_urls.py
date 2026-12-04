"""把存量 Qdrant payload 里的 dayi 药品详情链接改成站内搜索链接。

详情页 drugId 会随平台改版失效或指向无关专题，搜索结果页始终能落到相关药品。
用法（容器内）：python rag/fix_dayi_urls.py
"""
from __future__ import annotations

from urllib.parse import quote

from config import AUTHORITY_COLLECTION, COLLECTION
from rag.store import qdrant

OLD = "m.dayi.org.cn/drug/"
BAD_KEYWORD = ("%C2%B7", "%E4%B8%93%E9%A2%98")  # 编码后的“·”“专题”：教学标题拼出的无效搜索词


def _is_bad(value: str, keyword: str = "") -> bool:
    if OLD in value:
        return True
    if "m.dayi.org.cn/search?keyword=" in value and any(code in value for code in BAD_KEYWORD):
        return True
    # 之前被降级成首页的权威药品点，若有干净药名就升级成搜索页
    if value == "https://m.dayi.org.cn/" and keyword and "·" not in keyword and "专题" not in keyword:
        return True
    return False
FIELDS = ("url", "source_url", "evidence_url", "doi_or_url")


def _search_url(keyword: str) -> str:
    # 教学切块的 title 常是“风热感冒-药品专题·适应症与用法”，拼进搜索词只会跳到无关结果
    word = (keyword or "").strip()
    if not word or "专题" in word or "·" in word:
        return "https://m.dayi.org.cn/"
    return f"https://m.dayi.org.cn/search?keyword={quote(word)}"


def fix_collection(client, name: str) -> int:
    changed = 0
    offset = None
    while True:
        points, offset = client.scroll(name, limit=256, offset=offset, with_payload=True)
        updates = []
        for point in points:
            payload = dict(point.payload or {})
            keyword = payload.get("drug_name") or payload.get("name") or payload.get("title") or ""
            touched = False
            for field in FIELDS:
                value = payload.get(field)
                if isinstance(value, str) and _is_bad(value, str(keyword)):
                    payload[field] = _search_url(str(keyword))
                    touched = True
            urls = payload.get("source_urls")
            if isinstance(urls, list):
                new_urls = []
                for url in urls:
                    if isinstance(url, str) and _is_bad(url, str(keyword)):
                        url = _search_url(str(keyword))
                        touched = True
                    new_urls.append(url)
                if touched:
                    payload["source_urls"] = new_urls
            sources = payload.get("sources")
            if isinstance(sources, list):
                new_sources = []
                for src in sources:
                    if isinstance(src, dict) and isinstance(src.get("url"), str) and _is_bad(src["url"], str(keyword)):
                        src = {**src, "url": _search_url(str(keyword))}
                        touched = True
                    new_sources.append(src)
                if touched:
                    payload["sources"] = new_sources
            if touched:
                updates.append({"id": point.id, "payload": payload})
        for item in updates:
            client.set_payload(name, payload=item["payload"], points=[item["id"]], wait=False)
        changed += len(updates)
        if offset is None:
            break
    return changed


def main() -> int:
    client = qdrant()
    total = 0
    for collection in (COLLECTION, AUTHORITY_COLLECTION):
        try:
            total += fix_collection(client, collection)
        except Exception as exc:
            print(f"{collection} skip: {type(exc).__name__}")
    print(f"updated {total} points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
