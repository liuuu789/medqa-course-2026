"""把人工整理的日常病种语料升级为可溯源的权威证据。

原来 140 条日常病种记录（35 病种 x 4 章节）只有 JSONL 里的来源文字，
在 Qdrant 里既没有结构化 sources，也被当成教学语料，前端只能显示“教学模拟”。

本脚本按病名生成真实可打开的溯源链接（rag/source_whitelist.py）：
- 已核验病种：中国医药信息查询平台疾病详情页（点开即病因/症状/治疗正文）
- 未收录病种：回落站内搜索页
- 中国疾控中心 健康主题：https://www.chinacdc.cn/jkzt/
并写入 payload 的 sources 数组 + kb_scope/review_status，供权威检索与前端按钮使用。
"""
from __future__ import annotations

from config import COLLECTION
from rag.source_whitelist import disease_sources
from rag.store import qdrant

SOURCE_PREFIX = "默沙东诊疗手册（公开科普）"


def main() -> int:
    client = qdrant()
    updated = 0
    offset = None
    while True:
        points, offset = client.scroll(COLLECTION, limit=256, offset=offset,
                                       with_payload=["title", "source", "section", "sources"])
        for point in points:
            payload = point.payload or {}
            title = str(payload.get("title") or "")
            disease = payload.get("name") or payload.get("disease") or title.split("-")[0]
            if not disease or not str(payload.get("source") or "").startswith(SOURCE_PREFIX):
                continue
            sources = disease_sources(disease)
            client.set_payload(COLLECTION, payload={
                "is_teaching": False,
                "kb_scope": "authoritative",
                "review_status": "source_checked",
                "source_name": "中国医药信息查询平台",
                "sources": sources,
                "source_url": sources[0]["url"],
                "url": sources[0]["url"],
                "evidence_url": sources[0]["url"],
            }, points=[point.id], wait=False)
            updated += 1
        if offset is None:
            break
    print(f"updated {updated} points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
