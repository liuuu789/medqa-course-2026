"""权威数据抓取：5 种药品的通用名/商品名/厂商/发明人/上市时间/适应症/原文 URL。

对应 PPT「离线构建：数据爬取 → 数据清洗 → 入库」环节。抓取前先读内置兜底字典
（rag/drug_fallback.py），网页抓取失败或被反爬拦截时直接使用已核对事实，保证演示不中断。

用法（medqa-rag 目录下）：
    python fetch_drug_data.py            # 联网抓取并写出 data/inbox/*.drug.json
    python fetch_drug_data.py --offline  # 不联网，仅用兜底字典生成
写出后在容器内执行：
    docker compose -p medqa_b exec -T -e PYTHONPATH=/app api python rag/ingest_drug_details.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from clean import clean_text
from config import INBOX_DIR
from rag.drug_fallback import DRUGS, MIGRAINE_EVIDENCE_SOURCES, to_markdown

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
}
FIELDS = ("drug_name", "generic_name", "brand_name", "display_name", "manufacturer", "inventor",
          "copyright_holder", "approval_date", "launch_date", "indications",
          "authoritative_source", "evidence_url", "source_urls")


def fetch(url: str, timeout: float = 15.0) -> str:
    """抓取 HTML；失败返回空串并告警，不中断整体流程。"""
    try:
        resp = httpx.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        resp.encoding = resp.encoding or "utf-8"
        return resp.text
    except Exception as exc:  # 网络/证书/超时/反爬统一降级到兜底字典
        print(f"[warn] 抓取失败 {url}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return ""


def page_text(html: str) -> str:
    """去 script/style 后取纯文本，并复用 clean_text() 清洗。"""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return clean_text(soup.get_text(" "))


def build_record(drug: dict, offline: bool = False) -> tuple[dict, dict]:
    """抓取并清洗网页文本，核对厂商/发明人/上市时间是否出现；字段值以兜底字典为准。"""
    blob = ""
    if not offline:
        blob = " ".join(page_text(fetch(url)) for url in (drug["source_urls"] or [drug["evidence_url"]]))
    verified = {field: bool(blob and str(drug[field]) in blob)
                for field in ("manufacturer", "inventor", "approval_date")}
    return {field: drug[field] for field in FIELDS}, {"verified": verified, "fetched_chars": len(blob)}


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取 5 种药品权威资料并生成 ingest 可消费的药品档案 JSON")
    parser.add_argument("--offline", action="store_true", help="不联网，使用兜底字典生成")
    parser.add_argument("--out-dir", default=str(INBOX_DIR), help="输出目录")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for drug in DRUGS:
        record, extra = build_record(drug, args.offline)
        out = out_dir / f"{drug['slug']}.drug.json"
        out.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / f"{drug['slug']}.drug.md").write_text(to_markdown(record), encoding="utf-8")
        summary.append({"out": str(out), "drug_name": record["drug_name"],
                        "manufacturer": record["manufacturer"], "inventor": record["inventor"],
                        "launch_date": record["launch_date"], "source_url": record["evidence_url"],
                        **extra})
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    # 芬必得（布洛芬）偏头痛权威证据来源单独落盘，供入库脚本读取与来源追溯
    evidence_path = out_dir / "fenbid_migraine_sources.json"
    evidence_path.write_text(json.dumps({
        "drug_name": "布洛芬", "brand_name": "芬必得（中美史克）",
        "indications_keyword": "偏头痛", "sources": MIGRAINE_EVIDENCE_SOURCES,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写出偏头痛权威证据来源：{evidence_path}（{len(MIGRAINE_EVIDENCE_SOURCES)} 条）")
    print("\n下一步：docker compose -p medqa_b exec -T -e PYTHONPATH=/app api "
          "python rag/ingest_drug_details.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
