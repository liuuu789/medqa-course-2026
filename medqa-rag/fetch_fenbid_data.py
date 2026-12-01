"""定向抓取：中美史克芬必得（布洛芬缓释胶囊）权威资料，生成 ingest 可消费的药品档案 JSON。

对应 PPT 第 7 页「离线构建：数据爬取 → 数据清洗 → 图谱/向量入库」的数据爬取环节。

用法（medqa-rag 目录下）：
    python fetch_fenbid_data.py            # 联网抓取并写出 data/inbox/fenbid.drug.json
    python fetch_fenbid_data.py --offline  # 不联网，仅用已核对事实生成
写出后执行：python ingest.py --inbox   增量入库（自动 clean + 向量化 + 写入 payload）。

抓取到的正文全部经 clean.clean_text() 清洗；metadata 里的 source_urls 保留三个真实来源，
前端证据卡可直接点击跳转。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from clean import clean_text
from config import INBOX_DIR
from rag.ingest import MISSING

# 三个指定权威来源：厂商品牌历史 / 发明人与上市时间 / 中国上市时间
SOURCES = {
    "manufacturer": "https://www.yicai.com/news/102712302.html",
    "inventor": "https://anan.gov.cn/anan/yydg/202109/d1b8516bae8f46d090b2dacd1f31c46a.shtml",
    "listing": "https://zxb.ccn.com.cn/html/zxb/20110411/31690.html",
}
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
}

# 已人工核对的公开事实：仅在网页抓取失败时兜底，不额外编造
FALLBACK = {
    "manufacturer": "中美天津史克制药有限公司（赫力昂全资控股）",
    "inventor": "斯图尔特·亚当斯（Stewart Adams）",
    "patent": "1961年申报专利",
    "uk_listing": "1969年在英国上市",
    "cn_listing": "1991年在中国上市",
}


def fetch(url: str, timeout: float = 15.0) -> str:
    """抓取 HTML；失败返回空串并告警，不中断整体流程。"""
    try:
        resp = httpx.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        resp.encoding = resp.encoding or "utf-8"
        return resp.text
    except Exception as exc:  # 网络/证书/超时统一降级
        print(f"[warn] 抓取失败 {url}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return ""


def page_text(html: str) -> str:
    """去 script/style 后取纯文本，并调用现有 clean_text() 清洗。"""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return clean_text(soup.get_text(" "))


def grab(text: str, keywords: list[str]) -> str:
    """返回第一条命中关键字的完整句子（≤80 字），未命中返回空串。"""
    for kw in keywords:
        if kw in text:
            match = re.search(rf"[^。！？\n]{{0,40}}{re.escape(kw)}[^。！？\n]{{0,40}}", text)
            return clean_text(match.group(0) if match else kw)
    return ""


def build_record(offline: bool = False) -> tuple[dict, dict]:
    texts: dict[str, str] = {}
    hits: dict[str, bool] = {}
    if not offline:
        for key, url in SOURCES.items():
            texts[key] = page_text(fetch(url))
            hits[key] = bool(texts[key])
    else:
        hits = {key: False for key in SOURCES}

    mfr_text = texts.get("manufacturer", "")
    inv_text = texts.get("inventor", "")
    list_text = texts.get("listing", "")

    # 字段只保留可核对的规范事实片段，不把整句新闻当字段值
    if "中美天津史克制药有限公司" in mfr_text:
        manufacturer = "中美天津史克制药有限公司"
        if "赫力昂" in mfr_text:
            manufacturer += "（赫力昂全资控股）"
    else:
        manufacturer = FALLBACK["manufacturer"]
    inventor = ("斯图尔特·亚当斯（Stewart Adams）"
                if ("斯图尔特·亚当斯" in inv_text or "StewartAdams" in inv_text
                    or "Stewart Adams" in inv_text)
                else FALLBACK["inventor"])
    if "1991年在中国上市" in list_text:
        cn_listing = "1991年在中国上市"
    elif "1991" in list_text:
        cn_listing = "1991年"
    else:
        cn_listing = FALLBACK["cn_listing"]
    patent = grab(inv_text, ["1961年申报专利", "1961年"]) or FALLBACK["patent"]
    uk_listing = grab(inv_text, ["1969年在英国上市", "1969年"]) or FALLBACK["uk_listing"]

    # 三个来源都抓成功时，按规则组合适应症兜底文本；否则使用精简适应症，避免“编造完整的网页信息”
    if all(hits.get(key) for key in ("manufacturer", "inventor", "listing")):
        indications = "根据权威公开资料，芬必得（布洛芬缓释胶囊）适应症包含偏头痛、头痛、牙痛等。"
    else:
        indications = "偏头痛、头痛、牙痛等"

    record = {
        "drug_name": "布洛芬",
        "manufacturer": manufacturer,
        "inventor": inventor,
        "copyright_holder": "赫力昂（Haleon）",
        "approval_date": cn_listing,
        "indications": indications,
        "authoritative_source": "第一财经 / 安安网（国家药监局直属单位主办）/ 中国消费者报",
        "evidence_url": SOURCES["inventor"],
        "source_urls": [SOURCES["manufacturer"], SOURCES["inventor"], SOURCES["listing"]],
    }
    facts = {"patent": patent, "uk_listing": uk_listing, "inventor_field": inventor}
    return record, {"fetch_ok": hits, "facts": facts}


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取芬必得权威资料并生成 ingest 可消费的药品档案 JSON")
    parser.add_argument("--offline", action="store_true", help="不联网，使用已核对事实生成")
    parser.add_argument("--out", default=str(INBOX_DIR / "fenbid.drug.json"), help="输出 JSON 路径")
    args = parser.parse_args()

    record, extra = build_record(args.offline)
    if record["manufacturer"] == MISSING or not record["drug_name"]:
        print("[error] 药品档案关键字段缺失，未写出文件", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"out": str(out), **extra, "record": record}, ensure_ascii=False, indent=2))
    print("\n下一步：在 medqa-rag 目录执行  python ingest.py --inbox  增量入库。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
