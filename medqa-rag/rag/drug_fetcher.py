"""药品厂家动态抓取：openFDA + 中国医药信息查询平台，取不到如实标注。

对外只暴露 fetch_manufacturer_from_api(drug_name)：
- 命中返回 {"manufacturer": 真实厂家, "source": "openFDA"/"中国医药信息查询平台"}
- 未命中返回 {"manufacturer": "暂无公开权威数据", "source": "API未收录"}
结果带 TTL 落本地 JSON 缓存，避免同一药品重复请求。
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MISSING_MANUFACTURER = "暂无公开权威数据"
CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "authority" / "drug_manufacturer_cache.json"
CACHE_TTL = 24 * 3600
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
_lock = threading.Lock()
_EN_CACHE: dict = {"mtime": 0.0, "data": {}}


def _get(url: str, timeout: float = 3.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "ignore")


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(data: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _cached(key: str, ttl: float) -> dict:
    with _lock:
        entry = _load_cache().get(key)
    if entry and time.time() - float(entry.get("fetched_at", 0)) < ttl:
        return {k: v for k, v in entry.items() if k != "fetched_at"}
    return {}


def _remember(key: str, value: dict) -> dict:
    with _lock:
        data = _load_cache()
        data[key] = {**value, "fetched_at": time.time()}
        _save_cache(data)
    return value


def _lookup_en(name: str) -> str:
    """本地中英药品名映射表，覆盖常见通用名，避免翻译接口限流。"""
    path = Path(__file__).resolve().parent.parent / "resource" / "dict" / "drug_en_alias.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    if _EN_CACHE["mtime"] != mtime:
        try:
            _EN_CACHE["data"] = json.loads(path.read_text(encoding="utf-8"))
            _EN_CACHE["mtime"] = mtime
        except (OSError, ValueError):
            return ""
    return str(_EN_CACHE["data"].get(name) or "")


def _english_name(name: str) -> str:
    """中文药名 → 英文通用名：本地映射优先，其次 MyMemory 翻译（缓存 30 天）。"""
    if re.fullmatch(r"[A-Za-z0-9 .\-']+", name):
        return name
    base = re.sub(r"^(?:盐酸|硫酸|琥珀酸|酒石酸|富马酸|枸橼酸|醋酸|磷酸)", "", name)
    base = re.sub(r"[（(].*?[）)]", "", base).strip()
    bare = re.sub(r"(鼻喷雾剂|喷雾剂|吸入粉雾剂|气雾剂|肠溶软胶囊|缓释胶囊|分散片|口崩片|"
                  r"含片|贴片|缓释片|滴眼液|滴耳液|搽剂|凝胶|乳膏|软膏|洗剂|糖浆|胶囊|"
                  r"颗粒|口服液|注射液|喷雾|酊|片|散|栓|丸|贴|膜)$", "", base).strip()
    for candidate in (name, base, bare):
        mapped = _lookup_en(candidate)
        if mapped:
            return mapped
    key = f"english::{name}"
    cached = _cached(key, 30 * 86400)
    if cached:
        return cached.get("english", "")
    try:
        url = ("https://api.mymemory.translated.net/get?q="
               + urllib.parse.quote(name) + "&langpair=zh-CN|en")
        payload = json.loads(_get(url, timeout=6))
        text = str((payload.get("responseData") or {}).get("translatedText") or "").strip()
    except Exception:  # noqa: BLE001
        return ""
    text = re.sub(r"\s+", " ", text)
    if not text or not re.fullmatch(r"[A-Za-z0-9 .\-']+", text):
        return ""
    return _remember(key, {"english": text}).get("english", "")


def _chembl_launch(english: str) -> str:
    """ChEMBL 首次批准年份，补 Wikidata 缺失的上市时间。"""
    if not english:
        return ""
    key = f"chembl::{english.lower()}"
    cached = _cached(key, 7 * 86400)
    if cached:
        return cached.get("launch_date", "")
    molecules = []
    query = urllib.parse.quote(english.lower())
    urls = (f"https://www.ebi.ac.uk/chembl/api/data/molecule.json?pref_name__iexact={query}&limit=1",
            f"https://www.ebi.ac.uk/chembl/api/data/molecule/search.json?q={query}&limit=3")
    for url in urls:
        for _ in range(1):
            try:
                molecules = json.loads(_get(url, timeout=4)).get("molecules") or []
            except Exception:  # noqa: BLE001
                continue
            if molecules:
                break
        if molecules:
            break
    if not molecules:
        return ""
    year = ""
    for molecule in molecules:
        if str(molecule.get("pref_name") or "").lower() == english.lower():
            year = str(molecule.get("first_approval") or "")
            break
    if not year and molecules:
        year = str(molecules[0].get("first_approval") or "")
    return _remember(key, {"launch_date": year}).get("launch_date", "")


def _from_openfda(name: str) -> dict:
    """openFDA 药品标签：中文名先翻译成英文通用名再查。"""
    candidates = []
    if re.fullmatch(r"[A-Za-z0-9 .\-']+", name):
        candidates.append(name)
    english = _english_name(name)
    for candidate in (english, english.lower(), english.title()):
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    for candidate in candidates:
        for field in ("openfda.generic_name", "openfda.brand_name"):
            url = ("https://api.fda.gov/drug/label.json?search="
                   + urllib.parse.quote(f'{field}:"{candidate}"') + "&limit=1")
            try:
                payload = json.loads(_get(url))
            except Exception:  # noqa: BLE001
                continue
            results = payload.get("results") or []
            if not results:
                continue
            brand = results[0].get("openfda") or {}
            manufacturers = brand.get("manufacturer_name") or []
            if manufacturers and str(manufacturers[0]).strip():
                return {"manufacturer": str(manufacturers[0]).strip(), "source": "openFDA"}
    return {}


def _from_dayi(name: str) -> dict:
    """中国医药信息查询平台：站内搜索 → 取前两个药品详情页提取生产厂家。"""
    try:
        html = _get("https://www.dayi.org.cn/search?keyword=" + urllib.parse.quote(name))
    except Exception:  # noqa: BLE001
        return {}
    for drug_id in re.findall(r"/drug/(\d+)", html)[:2]:
        try:
            page = _get(f"https://www.dayi.org.cn/drug/{drug_id}")
        except Exception:  # noqa: BLE001
            continue
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        if not title or name not in title.group(1):
            continue
        match = re.search(
            r"(?:生产厂家|生产企业|生产厂商|生产企业名称|上市许可持有人)[：:]\s*([^<\n]{2,40})",
            page)
        if match:
            manufacturer = re.sub(r"\s+", " ", match.group(1)).strip()
            if manufacturer:
                return {"manufacturer": manufacturer, "source": "中国医药信息查询平台"}
    return {}


def fetch_manufacturer_from_api(drug_name: str) -> dict:
    """动态抓取真实厂家；失败如实返回“暂无公开权威数据 / API未收录”，绝不编造。"""
    name = re.sub(r"[（(].*?[）)]", "", str(drug_name or "")).strip()
    if not name:
        return {"manufacturer": MISSING_MANUFACTURER, "source": "API未收录"}
    with _lock:
        cached = _load_cache().get(name)
    if (cached and cached.get("manufacturer") != MISSING_MANUFACTURER
            and time.time() - float(cached.get("fetched_at", 0)) < CACHE_TTL):
        return {"manufacturer": cached.get("manufacturer") or MISSING_MANUFACTURER,
                "source": cached.get("source") or "API未收录"}
    result = {"manufacturer": MISSING_MANUFACTURER, "source": "API未收录"}
    for fetcher in (_from_openfda, _from_dayi):
        try:
            hit = fetcher(name)
        except Exception:  # noqa: BLE001
            hit = {}
        if hit.get("manufacturer"):
            result = hit
            break
    with _lock:
        data = _load_cache()
        data[name] = {**result, "fetched_at": time.time()}
        _save_cache(data)
    return result


def _field_from_html(html: str, label: str) -> str:
    """从 dayi 移动版详情页提取“规格/用法用量/适应症”等字段文本。"""
    pattern = rf"<p[^>]*>{label}</p>.*?<div[^>]*item-content[^>]*>(.*?)</div>"
    match = re.search(pattern, html, re.S)
    if not match:
        return ""
    text = re.sub(r"<[^>]+>", " ", match.group(1))
    return re.sub(r"\s+", " ", text).strip()[:200]


def _from_dayi_detail(name: str) -> dict:
    """dayi 移动版详情页：真实抓取规格、用法用量、适应症。"""
    try:
        html = _get("https://www.dayi.org.cn/search?keyword=" + urllib.parse.quote(name))
    except Exception:  # noqa: BLE001
        return {}
    for drug_id in list(dict.fromkeys(re.findall(r"/drug/(\d+)", html)))[:1]:
        try:
            page = _get(f"https://m.dayi.org.cn/drug/{drug_id}")
        except Exception:  # noqa: BLE001
            continue
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        if not title or name not in title.group(1):
            continue
        detail = {
            "dosage_form": _field_from_html(page, "规格"),
            "usage": _field_from_html(page, "用法用量"),
            "indications": _field_from_html(page, "适应症"),
            "source": "中国医药信息查询平台",
            "url": f"https://m.dayi.org.cn/drug/{drug_id}",
        }
        if detail["dosage_form"] or detail["usage"]:
            return detail
    return {}


def fetch_drug_detail(drug_name: str, need_detail: bool = True) -> dict:
    """抓取厂家/发明人/上市时间；need_detail=False 时跳过较慢的说明书详情抓取。"""
    name = re.sub(r"[（(].*?[）)]", "", str(drug_name or "")).strip()
    if not name:
        return {"manufacturer": MISSING_MANUFACTURER, "dosage_form": "", "usage": "", "source": "API未收录"}
    key = f"detail10::{int(need_detail)}::{name}"
    with _lock:
        cached = _load_cache().get(key)
    if cached and time.time() - float(cached.get("fetched_at", 0)) < CACHE_TTL:
        return {k: v for k, v in cached.items() if k != "fetched_at"}
    english = _english_name(name)
    is_chinese = not re.fullmatch(r"[A-Za-z0-9 .\-']+", name)
    with ThreadPoolExecutor(max_workers=3) as pool:
        maker_job = pool.submit(fetch_manufacturer_from_api, name)
        dayi_job = pool.submit(_from_dayi_detail, name) if (need_detail and is_chinese) else None
        launch_job = pool.submit(_chembl_launch, english) if english else None
        try:
            detail = dayi_job.result() if dayi_job else {}
        except Exception:  # noqa: BLE001
            detail = {}
        launch = launch_job.result() if launch_job else ""
        manufacturer = maker_job.result()
    if any(suffix in name for suffix in ("补充剂", "制剂", "复方")):
        launch = ""
    maker = manufacturer.get("manufacturer") or ""
    maker_source = manufacturer.get("source") or "API未收录"
    detail = {"dosage_form": "", "usage": "", "indications": "", "url": "", **detail}
    result = {"manufacturer": maker or MISSING_MANUFACTURER,
              "manufacturer_source": maker_source,
              "inventor": "",
              "launch_date": launch or "",
              "dosage_form": detail.get("dosage_form") or "",
              "usage": detail.get("usage") or "",
              "indications": detail.get("indications") or "",
              "url": detail.get("url") or "",
              "source": detail.get("source") or maker_source or "API未收录"}
    with _lock:
        data = _load_cache()
        data[key] = {**result, "fetched_at": time.time()}
        _save_cache(data)
    return result
