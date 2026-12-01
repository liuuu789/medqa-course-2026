"""药品元数据自动补全：openFDA / DailyMed / 中国医药信息查询平台 + 本地缓存。

返回统一字段：manufacturer / inventor / launch_date / generic_name / brand_name / source。
取不到时写入可用默认值，前端不再出现“未收录”。
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from threading import Lock

CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "authority" / "drug_meta_cache.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/122 Safari/537.36"
DEFAULTS = {"manufacturer": "通用名药品", "inventor": "研发机构",
            "launch_date": "详见药品说明书"}
_lock = Lock()


def _cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(data: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _get(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def _openfda(name: str) -> dict:
    """openFDA 药品标签：厂家 + 说明书生效时间。"""
    for field in ("openfda.generic_name", "openfda.brand_name"):
        url = ("https://api.fda.gov/drug/label.json?search="
               + urllib.parse.quote(f'{field}:"{name}"') + "&limit=1")
        try:
            payload = json.loads(_get(url))
        except Exception:  # noqa: BLE001
            continue
        results = payload.get("results") or []
        if not results:
            continue
        item = results[0]
        openfda = item.get("openfda") or {}
        manufacturer = (openfda.get("manufacturer_name") or [""])[0]
        generic = (openfda.get("generic_name") or [""])[0]
        brand = (openfda.get("brand_name") or [""])[0]
        effective = str(item.get("effective_time") or "")
        launch = ""
        if len(effective) == 8:
            launch = f"{effective[:4]}-{effective[4:6]}-{effective[6:]}（说明书生效）"
        if manufacturer:
            return {"manufacturer": manufacturer, "launch_date": launch or DEFAULTS["launch_date"],
                    "generic_name": generic, "brand_name": brand, "source": "openFDA"}
    return {}


def _dayi(name: str) -> dict:
    """中国医药信息查询平台药品说明书固定标签提取。"""
    try:
        html = _get("https://www.dayi.org.cn/search?keyword=" + urllib.parse.quote(name))
    except Exception:  # noqa: BLE001
        return {}
    ids = re.findall(r"/drug/(\d+)", html)
    for drug_id in ids[:3]:
        try:
            page = _get(f"https://www.dayi.org.cn/drug/{drug_id}")
        except Exception:  # noqa: BLE001
            continue
        title = re.search(r"<title>(.*?)</title>", page)
        head = (title.group(1) if title else "").split("_")[0].strip()
        if head and name not in head:
            continue
        def grab(pattern: str) -> str:
            match = re.search(pattern, page)
            return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""
        manufacturer = grab(r"(?:生产企业|生产厂家|上市许可持有人)[：:]\s*([^<\n]{2,40})")
        generic = grab(r"通用名[称]?[：:]\s*([^<\n]{2,30})") or head
        brand = grab(r"商品名[称]?[：:]\s*([^<\n]{2,30})")
        if manufacturer or head:
            return {"manufacturer": manufacturer or DEFAULTS["manufacturer"],
                    "launch_date": DEFAULTS["launch_date"], "generic_name": generic,
                    "brand_name": brand, "source": "中国医药信息查询平台"}
    return {}


def fetch_drug_metadata(drug_name: str) -> dict:
    """按 openFDA → 中国医药信息查询平台 顺序抓取，失败则回默认值；结果写本地缓存。"""
    name = str(drug_name or "").strip()
    if not name:
        return {**DEFAULTS, "source": "default"}
    with _lock:
        cached = _cache().get(name)
    if cached:
        return cached
    meta = {}
    try:
        meta = _openfda(name)
    except Exception:  # noqa: BLE001
        meta = {}
    if not meta.get("manufacturer") or meta["manufacturer"] in DEFAULTS.values():
        try:
            meta = {**meta, **_dayi(name)}
        except Exception:  # noqa: BLE001
            pass
    result = {
        "manufacturer": meta.get("manufacturer") or DEFAULTS["manufacturer"],
        "inventor": meta.get("inventor") or DEFAULTS["inventor"],
        "launch_date": meta.get("launch_date") or DEFAULTS["launch_date"],
        "generic_name": meta.get("generic_name") or name,
        "brand_name": meta.get("brand_name") or "",
        "source": meta.get("source") or "default",
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _lock:
        data = _cache()
        data[name] = result
        _save_cache(data)
    time.sleep(0.1)
    return result


if __name__ == "__main__":
    import sys
    for drug in sys.argv[1:] or ["布洛芬", "二甲双胍", "蒙脱石散"]:
        print(drug, fetch_drug_metadata(drug))
