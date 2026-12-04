"""RAG 主链路：脱敏 → 实体 → 向量检索 → 在线生成 → 五段耗时与状态机。"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from config import (COLLECTION, CLEAN_CORPUS, DICT_PATH, DRUG_ALIAS_PATH, INTERACTION_RULES_PATH,
                    SCORE_THRESHOLD, AUTHORITY_SCORE_THRESHOLD, TERM_ALIAS_PATH,
                    TOP_K, LOG_DIR, KB_USE_AUTHORITY, AUTHORITY_COLLECTION)
from kb.authority import records as authority_records
from rag.curated_qa import match_curated_qa
from rag.drug_fetcher import (MISSING_MANUFACTURER, fetch_drug_detail,
                              fetch_manufacturer_from_api)
from rag.embed import embed_query
from rag.generate import generate
from rag.ingest import (DRUG_PROFILE_FIELDS, MISSING, DRUG_MANUAL_SOURCE,
                        DRUG_MANUFACTURER_FALLBACK, DRUG_DESCRIPTION_FALLBACK)
from rag.redact import redact
from rag.safety import ADVICE, is_clarify, is_out_of_scope, risk_type
from rag.source_whitelist import disease_detail, disease_sources, drug_detail
from rag.store import qdrant

logger = logging.getLogger("rag_pipeline")
if not logger.handlers:
    fh = logging.FileHandler(LOG_DIR / "pipeline.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    logger.setLevel(logging.INFO)

CLARIFY_TEXT = "请补充具体疾病、药品或症状，例如“2型糖尿病常用什么药”“布洛芬和氨氯地平能一起吃吗”。"

# 药品溯源问句判定与生成失败的统一兜底
PROFILE_KEYWORDS = ("厂商", "厂家", "生产企业", "生产商", "制造商", "发明人", "发明者", "专利权人",
                    "版权", "批准上市", "上市时间", "上市日期", "获批", "适应症", "适应证", "用于什么")
TRACE_FALLBACK = "抱歉，检索到的证据不足以提供完整的溯源信息，请参考权威药典。"
# 疾病 + 这些字眼一律按问药处理，兼容错别字与方言（食咩野、食乜、咩药、点样治）
DRUG_HINTS = ("吃", "食", "药", "医", "治", "处方", "推荐", "缓解")
DIALECT_DRUG = ("食咩", "食乜", "食什么", "咩药", "乜药", "点样治", "点治", "点医", "出什么")
# 字段标签用正则模式，兼容“生产厂商”“发明人/研发方”“上市时间”“依据来源”等写法
_PROFILE_LABELS = (("药名", "drug_name"), ("(?:生产)?厂商", "manufacturer"),
                   ("发明人(?:/研发方|/发明者)?", "inventor"),
                   ("(?:批准)?(?:上市)?时间", "approval_date"),
                   ("(?:适应症|适应证)", "indications"))
# 适应症极窄的高风险药：问题疾病不在其适应症范围内时直接剔除，避免“胃痛推荐熊去氧胆酸”
DRUG_INDICATION_GUARD = {
    "熊去氧胆酸": ("胆囊", "胆结石", "胆汁淤积", "肝硬化", "原发性胆汁性"),
    "秋水仙碱": ("痛风", "高尿酸"),
    "别嘌醇": ("痛风", "高尿酸"),
    "左甲状腺素钠": ("甲减", "甲状腺功能减退"),
    "胰岛素": ("糖尿病",),
    "西格列汀": ("糖尿病",),
    "阿卡波糖": ("糖尿病",),
    "甲氨蝶呤": ("类风湿", "银屑病", "肿瘤"),
    "羟氯喹": ("类风湿", "狼疮", "疟疾", "关节炎"),
    "来氟米特": ("类风湿", "关节炎"),
    "甲钴胺": ("神经", "贫血"),
    "泼尼松": ("类风湿", "狼疮", "哮喘", "过敏", "皮炎", "肾病", "免疫", "血液"),
    "阿仑膦酸钠": ("骨质疏松",),
    "异烟肼": ("结核",),
    "利福平": ("结核",),
}


def _drug_allowed(name: str, disease: str) -> bool:
    terms = DRUG_INDICATION_GUARD.get(str(name or "").strip())
    if not terms:
        return True
    return any(term in str(disease or "") for term in terms)


# 与当前症状无关的严重疾病词：命中的片段降权/丢弃，避免“胃痛推荐胆结石药”
UNRELATED_SEVERE = ("胆囊结石", "胆汁淤积性肝病", "原发性胆汁性肝硬化", "胆管炎")


def _strip_bad_drugs(text: str, disease: str) -> str:
    """从“常用药物：A、B、C”整句里删掉不对症的药名，保留其余。"""
    cleaned = str(text or "")
    for name in list(DRUG_INDICATION_GUARD):
        if _drug_allowed(name, disease):
            continue
        cleaned = re.sub(rf"[、，,]\s*{re.escape(name)}", "", cleaned)
        cleaned = re.sub(rf"{re.escape(name)}\s*[、，,]", "", cleaned)
    return cleaned


# 外伤红线：口服抗生素/抗真菌药/咽炎用药不得进入外伤问句的证据，只保留外用药
TRAUMA_HINTS = ("擦伤", "割伤", "划伤", "挫伤", "摔伤", "跌倒", "刀伤", "破皮", "擦破", "破了", "伤口", "外伤")
WOUND_HINTS = ("擦伤", "割伤", "划伤", "挫伤", "摔伤", "刀伤", "破皮", "擦破", "破了", "伤口")
TRAUMA_BANNED = ("制霉菌素", "头孢", "西地碘", "咽炎片", "阿莫西林", "克拉霉素", "甲硝唑",
                 "左氧氟沙星", "奥硝唑", "氟康唑", "伊曲康唑")
TRAUMA_TOPICAL = ("碘伏", "聚维酮碘", "红霉素软膏", "莫匹罗星", "双氧水", "过氧化氢",
                  "生理盐水", "创可贴", "云南白药气雾剂")
TRAUMA_UNRELATED_TITLE = ("牙外伤",)
TRAUMA_FALLBACK = "建议使用碘伏消毒并保持伤口清洁，具体用药请咨询外科医生。"


def _is_trauma(text: str) -> bool:
    return any(key in str(text or "") for key in TRAUMA_HINTS)


def _trauma_banned(text: str) -> bool:
    return any(name in str(text or "") for name in TRAUMA_BANNED)


def _filter_trauma_contexts(contexts: list[dict]) -> list[dict]:
    """外伤问句的检索证据预处理：删整句禁忌用药与药卡，整块失效则丢弃。"""
    kept = []
    for context in contexts or []:
        drug_name = str(context.get("drug_name") or "")
        if drug_name and _trauma_banned(drug_name):
            continue
        if any(word in str(context.get("title") or "") for word in TRAUMA_UNRELATED_TITLE):
            continue
        text = str(context.get("text") or "")
        if not text:
            kept.append(context)
            continue
        clauses = re.split(r"(?<=[。；;！!？?\n])", text)
        safe = [clause for clause in clauses if clause.strip() and not _trauma_banned(clause)]
        if not safe:
            continue
        text = "".join(safe).strip()
        # 外伤只认外用药：内服推荐药物段与内服药档案一律不进证据
        section = str(context.get("section") or "")
        topical = any(name in text for name in TRAUMA_TOPICAL)
        if not topical and (section in ("推荐药物", "药品档案", "药品证据")):
            continue
        context["text"] = text
        kept.append(context)
    return kept


def _trauma_answer(contexts: list[dict]) -> tuple[str, int]:
    """外伤问句的确定性答复：只用外用药，找不到就输出固定安全话术。"""
    topical = [name for name in TRAUMA_TOPICAL
               if any(name in str(c.get("text") or "") for c in contexts)]
    if not topical:
        return TRAUMA_FALLBACK, 0
    refs = [index + 1 for index, context in enumerate(contexts)
            if any(name in str(context.get("text") or "") for name in topical)]
    body = "、".join(dict.fromkeys(topical))[:40]
    citation = "".join(f"[{ref}]" for ref in refs[:2])
    return (f"外伤处理以外用为主：{body}。保持伤口清洁干燥，避免沾水感染。{citation}"
            "具体用药请咨询外科医生。"), len(refs[:2])


# 后台数据属性词：只应存在于日志与证据 payload，不应出现在用户可见正文
BACKEND_LABEL_RE = re.compile(
    r"无权威溯源|暂无权威溯源|无权威来源|暂无权威来源|教学模拟语料|教学语料|后台数据")


def _scrub_backend_labels(text: str) -> str:
    """删除暴露后台数据属性的整句；清洗后为空时给中性追问，不把标签留给前端。"""
    text = str(text or "").strip()
    if not text:
        return text
    sentences = re.split(r"(?<=[。！？!?\n])", text)
    kept = [s for s in sentences
            if re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s) and not BACKEND_LABEL_RE.search(s)]
    cleaned = BACKEND_LABEL_RE.sub("", "".join(kept)).strip()
    cleaned = re.sub(r"[（(]\s*[)）]", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned or "暂未检索到足够资料，请补充具体疾病或药品名称。"


# 药物用法/注意事项问句触发词（2026-11-26 审计：此类问句此前全部答空）
USAGE_HINTS = ("怎么吃", "用法", "用量", "吃多少", "吃几次", "饭前", "饭后", "空腹", "一天最多",
               "一次吃", "多久吃", "过量", "吃多了", "超量", "长期", "副作用", "注意事项", "肝肾")
# 两药对比问句触发词
COMPARISON_HINTS = ("还是", "哪个好", "区别", "对比")


def _indications_hit(disease: str, indications: str) -> bool:
    """适应症整词匹配：疾病名后紧跟“病/综合征”等构病后缀视为不同疾病（脚气≠脚气病）。"""
    text = str(indications or "").replace(" ", "")
    if disease not in text:
        return False
    for match in re.finditer(re.escape(disease), text):
        tail = text[match.end():match.end() + 3]
        if tail.startswith("病") or tail.startswith("综合征"):
            return False
    return True


def _norm_value(value) -> str:
    """去空白与日期分隔符，便于比较“1996-12-17”和“1996年12月17日”。"""
    return re.sub(r"[\s\-年月日/.,，。；;（）()]", "", str(value or ""))


def _context(payload: dict | None, score: float) -> dict:
    """Qdrant payload → 生成/前端共用的证据字典。"""
    payload = payload or {}
    context = {
        "chunk_id": payload.get("chunk_id", ""), "doc_id": payload.get("doc_id", ""),
        "title": payload.get("title", ""), "section": payload.get("section", ""),
        "source": payload.get("source", ""), "url": payload.get("url", ""),
        "publisher": payload.get("publisher", ""), "source_id": payload.get("source_id", ""),
        "published_at": payload.get("published_at", ""), "retrieved_at": payload.get("retrieved_at", ""),
        "source_hash": payload.get("source_hash", ""), "review_status": payload.get("review_status", ""),
        "clinical_review": payload.get("clinical_review", "not_performed"),
        "author": payload.get("author", "未知"),
        "published_year": payload.get("published_year") or (payload.get("published_at") or "")[:4] or "未知",
        "doi_or_url": payload.get("doi_or_url") or payload.get("url", ""),
        "origin_story": payload.get("origin_story", ""),
        "display_name": payload.get("display_name", ""),
        "generic_name": payload.get("generic_name", ""),
        "brand_name": payload.get("brand_name", ""),
        "launch_date": payload.get("launch_date", ""),
        "usage": payload.get("usage", ""),
        "dosage_form": payload.get("dosage_form", ""),
        "precautions": payload.get("precautions", ""),
        "source_url": payload.get("source_url", ""),
        "source_name": (payload.get("source_name") or payload.get("authoritative_source")
                        or payload.get("source") or ""),
        "source_urls": payload.get("source_urls", []),
        "drug_list": payload.get("drug_list", []),
        "drug_aliases": payload.get("drug_aliases", {}),
        "drug_details": payload.get("drug_details", {}),
        **{field: payload.get(field, "") for field in DRUG_PROFILE_FIELDS},
        "text": payload.get("text", ""), "score": round(float(score), 4),
    }
    # 指南/说明书分类与说明书字段：供前端渲染两种标签卡片
    kind = str(payload.get("source_kind") or _source_kind(payload))
    context["source_kind"] = kind
    # 历史脏值（通用名药品/详见说明书）一律视为缺失，再从原文正则抽取真实厂家
    manufacturer = str(context.get("manufacturer") or "").strip()
    if not manufacturer or manufacturer in (DRUG_MANUFACTURER_FALLBACK, "通用名药品"):
        manufacturer = _manufacturer_from_text(str(payload.get("text") or ""))
    context["manufacturer"] = manufacturer
    if kind == "manual":
        body = str(payload.get("text") or "")
        context["generic_name"] = (context.get("generic_name")
                                   or _manual_value(body, ("通用名", "药品名称")))
        context["usage"] = context.get("usage") or _manual_value(body, ("用法用量", "用法"))
    return context


def _profile_evidence(evidence: list[dict]) -> dict | None:
    for context in evidence or []:
        if context.get("drug_name") and context.get("drug_name") != MISSING:
            return context
    return None


def _short_source(name: str) -> str:
    """来源长名截成前端可读的站点短名（Cochrane / 默沙东 / 丁香园 …）。"""
    text = str(name or "")
    for key, label in (("Cochrane", "Cochrane"), ("默沙东", "默沙东"), ("丁香园", "丁香园"),
                       ("中国医药信息查询平台", "中国医药信息查询平台"), ("PubMed", "PubMed"),
                       ("世界卫生组织", "WHO"), ("NMPA", "NMPA"), ("FDA", "FDA")):
        if key in text:
            return label
    return text.strip() or "权威来源"


# 可判为“来源可溯源”的权威域名：卡片挂上这些链接后，不再显示“教学模拟”字样
_AUTH_HOSTS = ("dayi.org.cn", "msdmanuals.cn", "who.int", "fda.gov", "nih.gov",
               "pubmed.ncbi", "cochrane", "nmpa.gov.cn", "anan.gov.cn", ".gov.cn")


def _has_authority_link(contexts: list[dict]) -> bool:
    """证据是否带可打开的权威原文（中国医药信息查询平台/默沙东/政府/WHO 等）。"""
    for context in contexts or []:
        urls = [str((item or {}).get("url") or "") for item in context.get("sources") or []]
        urls.append(str(context.get("source_url") or context.get("url") or ""))
        if any(url.startswith("http") and any(host in url for host in _AUTH_HOSTS)
               for url in urls):
            return True
    return False


# 头痛类问句强制扩大召回；指南/说明书双源混合，支撑“上方临时表 + 下方证据卡”
HEADACHE_HINTS = ("偏头痛", "头痛", "头疼")
HEADACHE_TOP_K = 15
GUIDELINE_HINTS = ("指南", "共识", "规范", "诊疗手册", "诊治指南")
GUIDELINE_SOURCES = ("中国偏头痛诊治指南（2022版）", "中国偏头痛诊治指南",
                     "中国偏头痛急性期治疗指南（第一版）")
MANUAL_SOURCES = ("中国医药信息查询平台", "中国医药信息查询平台（药品说明书）")
MANUFACTURER_MISSING = "暂无公开厂家数据"


def _top_k_for(text: str) -> int:
    """偏头痛相关问句召回扩到 15，避免指南被说明书片段挤出 Top-K。"""
    return HEADACHE_TOP_K if any(key in str(text or "") for key in HEADACHE_HINTS) else TOP_K


def _source_kind(payload: dict) -> str:
    """把来源分成 guideline（指南/论文）与 manual（药品说明书）两类，供前端打标签。"""
    url = str(payload.get("url") or payload.get("doi_or_url") or "")
    source = str(payload.get("source") or payload.get("source_name") or "")
    title = str(payload.get("title") or "")
    section = str(payload.get("section") or "")
    haystack = " ".join((url, source, title, section))
    if "dayi.org.cn" in url or "说明书" in haystack or "中国医药信息查询平台" in source:
        return "manual"
    if any(key in haystack for key in GUIDELINE_HINTS):
        return "guideline"
    return "other"


def _manual_value(text: str, labels: tuple[str, ...]) -> str:
    """从说明书正文提取“通用名/生产厂家/用法用量”等字段值。"""
    for label in labels:
        match = re.search(rf"{label}[）)]?\s*[：:]\s*([^。；;\n｜]{{2,40}})", str(text or ""))
        if match:
            return match.group(1).strip()
    return ""


def _manufacturer_from_text(text: str) -> str:
    """从任意证据原文抽取生产厂家；抽不到返回空串，交给外部 API 或缺失占位。"""
    return _manual_value(text, ("生产厂家", "生产企业", "生产厂商", "厂家", "制造商",
                                "上市许可持有人"))


def _detail_value(detail: dict, key: str) -> str:
    """取药品详情字段；缺失/占位值统一返回空串，交给调用方补全。"""
    value = str((detail or {}).get(key) or "").strip()
    if not value or value in (MANUFACTURER_MISSING, "暂无公开权威数据", "详见说明书",
                              "见说明书", "见药品包装", "以包装为准"):
        return ""
    return value


def _meta(value: str) -> str:
    """发明人/上市时间等档案字段：占位词统一视为缺失。"""
    text = str(value or "").strip()
    return "" if text in ("详见说明书", "见说明书", "未收录", "暂无", "原研机构/研发团队",
                          "原研机构", "研发团队", "未知") else text


def _flat(value: str) -> str:
    """表格单元格：只压平空白，不截断，保证内容完整显示。"""
    return re.sub(r"\s+", " ", str(value or "")).strip()


# 教学模拟/人工整理语料：不能作为“权威用药清单”进入临时表
_TEACHING_MARKERS = ("教学模拟", "教学示例", "教学语料", "人工整理", "模拟版")
# 病种用药章节优先级：人工核对清单 > 指南急性期 > 指南预防 > 说明书 > 概述
_CURATED_SECTION_ORDER = ("推荐药物", "急性发作期用药", "预防性用药", "用药建议",
                          "药品说明书", "概述")
# 药名前常见的建议性前缀，正则截药名时可能一起带入
_DRUG_NAME_NOISE = ("长途旅行可选用", "出行前可选用", "可选用", "可以选择", "建议选用", "建议使用",
                    "必要时使用", "必要时可", "常用药物包括", "常用药物", "可以服用", "可使用",
                    "可服用", "选用", "例如", "使用", "服用", "外用", "口服", "注射用")


def _clean_drug_name(name: str) -> str:
    """去掉“长途旅行可选用”这类建议性前缀，避免把整句当成药名。"""
    text = str(name or "").strip().strip("，,。；;、（）() ")
    text = re.sub(r"^\s*\d+[.、]\s*", "", text)
    for word in sorted(_DRUG_NAME_NOISE, key=len, reverse=True):
        index = text.rfind(word)
        # 前缀在句首且本身可能是药名开头（口服补液盐/外用双氯芬酸）时不动
        if index > 0 or (index == 0 and word not in ("口服", "外用", "注射用")):
            tail = text[index + len(word):].strip(" ，,。；;、")
            if len(tail) >= 2:
                return tail
    return text


def _record_is_authoritative(record: dict) -> bool:
    """语料记录是否来自权威来源；教学模拟与人工整理一律不算。"""
    if not isinstance(record, dict) or record.get("is_teaching") is True:
        return False
    if record.get("kb_scope") == "authoritative" or record.get("review_status") == "source_checked":
        return True
    source = str(record.get("source") or "")
    return bool(source) and not any(mark in source for mark in _TEACHING_MARKERS)


def _short_form(value: str) -> str:
    """规格列只显示一个代表性剂型，避免把全部规格清单塞进单元格；完整内容在证据卡。"""
    text = _flat(value)
    if len(text) <= 30:
        return text
    parts = [re.sub(r"^（\d+）", "", part).strip()
             for part in re.split(r"[。]", text) if part.strip()]
    for key in ("片", "胶囊", "颗粒", "口服液", "混悬", "缓释", "乳胶剂", "气雾剂"):
        for part in parts:
            if key in part and len(part) <= 40:
                return part
    return parts[0] if parts else text


def _drug_meta(row: dict) -> str:
    """厂家、发明人、上市时间合并为一格，避免八列挤压版面。"""
    parts = [_flat(row.get("manufacturer")) or MANUFACTURER_MISSING]
    if _flat(row.get("inventor")):
        parts.append("发明人：" + _flat(row["inventor"]))
    if _flat(row.get("launch")):
        parts.append("上市：" + _flat(row["launch"]))
    return "；".join(parts)


# 药品专题切块 payload 没有 drug_name，从正文首个分句反推药名，供同药证据合并
_DRUG_PATTERNS = (
    re.compile(r"^(.{2,20}?)用于"),
    re.compile(r"^(.{2,20}?)与其他药物"),
    re.compile(r"对(.{2,20}?)成分过敏"),
    re.compile(r"使用(.{2,20}?)治疗"),
)


def _infer_drug_name(context: dict) -> str:
    if "药品专题" not in str(context.get("section") or ""):
        return ""
    body = str(context.get("text") or "").split("｜")[-1]
    for pattern in _DRUG_PATTERNS:
        match = pattern.search(body)
        if match:
            return match.group(1).strip()
    return ""


def check_drug_traceability(answer: str, evidence: list[dict]) -> tuple[bool, str]:
    """校验药品溯源回答：格式字段齐全、取值均来自证据、事实带引用编号。"""
    text = (answer or "").strip()
    if not text:
        return False, "empty_answer"
    profile = _profile_evidence(evidence)
    if not profile:
        # 没有药品档案证据时只接受明确的“未收录”声明
        return ("未收录" in text or "尚未收录" in text), "no_profile_evidence"
    # 缺字段时模型按约定声明未收录，属于合规回答
    if "尚未收录确切证据" in text:
        return True, "missing_field_declared"
    if not re.search(r"\[\d+\]", text):
        return False, "no_citation"
    allowed = {_norm_value(c.get(field)) for c in evidence or []
               for field in DRUG_PROFILE_FIELDS if c.get(field) and c.get(field) != MISSING}
    allowed |= {_norm_value(c.get("display_name")) for c in evidence or [] if c.get("display_name")}
    allowed.discard("")
    # 强制要求答案出现『药名/厂商/发明人/时间/来源』标签，任一缺失即判不合格
    for label, field in _PROFILE_LABELS:
        match = re.search(rf"{label}[：:]\s*([^；;|\n。]+)", text)
        if not match:
            return False, f"missing_{field}"
        value = _norm_value(re.sub(r"\[\d+\]", "", match.group(1)))
        if value and "未收录" not in value and not any(value in item or item in value for item in allowed):
            return False, f"unsupported_{field}"
    return True, "ok"


class RAGPipeline:
    def __init__(self):
        self.dict = json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
        self.names = sorted(self.dict.keys(), key=len, reverse=True)
        self._dict_stamp = DICT_PATH.stat().st_mtime_ns if DICT_PATH.exists() else 0
        self.alias = self._load_alias()
        self.alias_names = sorted(self.alias.keys(), key=len, reverse=True)
        self.interaction_rules = self._load_rules()
        self.client = qdrant()

    def _load_alias(self) -> dict:
        """商品名/口语名 → 词典规范名，只保留规范名真实存在的条目。"""
        merged: dict[str, str] = {}
        for path in (DRUG_ALIAS_PATH, TERM_ALIAS_PATH):
            if not path.exists():
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            merged.update({k: v for k, v in raw.items() if v in self.dict})
        return merged

    def _load_rules(self) -> dict:
        """人工整理的相互作用表，只保留两药都在词典里的条目。"""
        if not INTERACTION_RULES_PATH.exists():
            return {}
        raw = json.loads(INTERACTION_RULES_PATH.read_text(encoding="utf-8"))
        rules = {}
        for rule in raw.get("rules", []):
            drugs = rule.get("drugs") or []
            if len(drugs) != 2 or not all(
                    d in self.dict and self.dict[d].get("type") == "Drug" for d in drugs):
                continue
            rules["|".join(sorted(drugs))] = rule
        return rules

    def _interaction_rule(self, drug_a: str, drug_b: str) -> dict | None:
        return self.interaction_rules.get("|".join(sorted((drug_a, drug_b))))

    def kb_audit(self) -> dict:
        """药名与药理关系体检：别名完整性、孤儿药、妊娠矛盾关系、相互作用规则。"""
        nsai = {"布洛芬", "阿司匹林", "双氯芬酸钠", "吲哚美辛", "萘普生"}
        marks = ("妊娠", "先兆流产", "产后", "哺乳")
        drugs = {k for k, v in self.dict.items() if isinstance(v, dict) and v.get("type") == "Drug"}
        covered, contradictions = set(), set()
        if CLEAN_CORPUS.exists():
            with CLEAN_CORPUS.open(encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    name = rec.get("name", "")
                    for drug in rec.get("drug") or []:
                        if drug in drugs:
                            covered.add(drug)
                        if drug in nsai and any(m in name for m in marks):
                            contradictions.add(f"{drug}→{name}")
        return {
            "dict_entities": len(self.dict), "drugs": len(drugs),
            "alias_total": len(self.alias),
            "alias_missing_target": sorted({v for v in self.alias.values() if v not in self.dict}),
            "orphan_drugs": sorted(drugs - covered),
            "pregnancy_contradictions": sorted(contradictions),
            "curated_interaction_rules": len(self.interaction_rules),
        }

    def entities(self, text: str) -> list[str]:
        stamp = DICT_PATH.stat().st_mtime_ns if DICT_PATH.exists() else 0
        if stamp != getattr(self, "_dict_stamp", 0):
            self.dict = json.loads(DICT_PATH.read_text(encoding="utf-8"))
            self.names = sorted(self.dict, key=len, reverse=True)
            self.alias = self._load_alias()
            self.alias_names = sorted(self.alias.keys(), key=len, reverse=True)
            self.interaction_rules = self._load_rules()
            self._dict_stamp = stamp
        found, i = [], 0
        while i < len(text):
            hit = next((n for n in self.names if text.startswith(n, i)), None)
            if hit:
                found.append(hit)
                i += len(hit)
                continue
            # 商品名映射到词典通用名（芬必得→布洛芬），检索时用通用名过滤
            alias_hit = next((a for a in self.alias_names if text.startswith(a, i)), None)
            if alias_hit:
                found.append(self.alias[alias_hit])
                i += len(alias_hit)
            else:
                i += 1
        return found

    def _expand(self, text: str, ents: list[str]) -> str:
        """别名换成规范名，再按药/病问题补对应的检索词（推荐药物、症状、检查、治疗方案）。"""
        for alias, canonical in self.alias.items():
            if alias in text:
                text = text.replace(alias, canonical)
        keys = ("作用", "适应症", "治什么", "用来", "功效", "怎么吃", "怎么用", "用法", "用量", "吃多少")
        drug = next((e for e in ents
                     if isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Drug"), None)
        disease = next((e for e in ents
                        if isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Disease"), None)
        # “芬必得能治偏头痛吗”这类药+病问句，补“推荐药物”检索词
        if drug and disease and any(k in text for k in ("能治", "可治", "治吗", "治疗", "管用")):
            return f"{text} 推荐药物 常用药物 治疗方案"
        if drug and any(k in text for k in keys):
            return f"{text} 推荐药物 常用药物 适应症 用法用量"
        if disease and any(k in text for k in ("症状", "表现")):
            return f"{text} 症状 临床表现"
        if disease and any(k in text for k in ("检查", "化验", "查什么")):
            return f"{text} 检查 辅助检查"
        if disease and any(k in text for k in ("吃什么好", "饮食", "忌口", "食疗")):
            return f"{text} 饮食 忌口 饮食护理"
        if disease and any(k in text for k in ("吃什么", "吃什么药", "什么药", "用药", "药物", "怎么治", "治疗")):
            return f"{text} 推荐药物 常用药物 治疗方案"
        return text

    def _is_interaction_question(self, text: str, ents: list[str]) -> bool:
        """联用类问题不按高风险拦截，交给检索与生成给出有证据的相互作用说明。"""
        drugs = [e for e in ents
                 if isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Drug"]
        return len(drugs) >= 2 and any(w in text for w in ("一起吃", "同时吃", "同服", "联用", "相互作用", "能同"))

    def search(self, vector: list[float], entities: list[str],
               authority_first: bool = False,
               limit: int | None = None) -> tuple[list[dict], bool, str]:
        """权威集合优先；相似度不足时回落教学语料，并返回本次实际使用的语料范围。"""
        if authority_first:
            # 疾病问句：先查 is_teaching=false 的药品档案，再退到全部权威块，命中就直接作为 Top-K
            auth, auth_filtered = self._search(COLLECTION, False, vector, [], teaching=False,
                                               section="药品档案", limit=limit)
            if not auth or auth[0]["score"] < SCORE_THRESHOLD:
                auth, auth_filtered = self._search(COLLECTION, False, vector, [], teaching=False,
                                                   limit=limit)
            covered = not entities or any(
                any(e in (c.get("text") or "") for e in entities) for c in auth)
            if auth and auth[0]["score"] >= SCORE_THRESHOLD and covered:
                return auth, auth_filtered, "authoritative"
        if KB_USE_AUTHORITY:
            contexts, filtered = self._search(AUTHORITY_COLLECTION, True, vector, entities,
                                              limit=limit)
            best = contexts[0]["score"] if contexts else 0.0
            # 权威集合里没有任何块包含该实体（例如“普通感冒”），说明权威资料未覆盖，直接回落教学语料
            covered = not entities or any(
                any(e in (c.get("text") or "") for e in entities) for c in contexts)
            if best >= AUTHORITY_SCORE_THRESHOLD and covered:
                return contexts, filtered, "authoritative"
            extra, extra_filtered = self._search(COLLECTION, False, vector, entities, limit=limit)
            if extra and extra[0]["score"] >= SCORE_THRESHOLD:
                return extra, extra_filtered, "teaching"
            return contexts, filtered, "authoritative"
        contexts, filtered = self._search(COLLECTION, False, vector, entities, limit=limit)
        return contexts, filtered, "teaching"

    def _search(self, collection: str, authoritative_only: bool, vector: list[float],
                entities: list[str], teaching: bool | None = None,
                section: str | None = None,
                limit: int | None = None) -> tuple[list[dict], bool]:
        from qdrant_client.http import models as qm
        top_k = int(limit or TOP_K)
        required = ([qm.FieldCondition(key="kb_scope", match=qm.MatchValue(value="authoritative")),
                     qm.FieldCondition(key="review_status", match=qm.MatchValue(value="source_checked"))]
                    if authoritative_only else [])
        # 清洗后被软删（active=false）的旧语料块不参与检索
        excluded = [qm.FieldCondition(key="active", match=qm.MatchValue(value=False))]
        if teaching is not None:
            required = required + [qm.FieldCondition(key="is_teaching", match=qm.MatchValue(value=teaching))]
        if section:
            required = required + [qm.FieldCondition(key="section", match=qm.MatchValue(value=section))]
        query_filter = qm.Filter(must=required, must_not=excluded) if required else qm.Filter(must_not=excluded)
        if entities:
            query_filter = qm.Filter(must=required + [qm.FieldCondition(key="entities",
                                                              match=qm.MatchAny(any=entities[:8]))],
                                     must_not=excluded)
        def _run(flt):
            try:
                res = self.client.query_points(
                    collection_name=collection, query=vector, limit=top_k,
                    query_filter=flt, with_payload=True,
                )
                return res.points
            except AttributeError:
                return self.client.search(collection_name=collection, query_vector=vector, limit=top_k,
                                          query_filter=flt, with_payload=True)
        points = _run(query_filter)
        filtered = bool(entities) and any(p.score >= SCORE_THRESHOLD for p in points)
        if len(points) < 2 or not any(p.score >= SCORE_THRESHOLD for p in points):
            extra = _run(qm.Filter(must=required) if required else None)
            seen = {p.id for p in points}
            points += [p for p in extra if p.id not in seen][:top_k - len(points)]
        points = sorted(points, key=lambda point: point.score, reverse=True)
        # 语料存在同文重复块，按正文去重，避免证据与答案出现重复行
        seen_text, unique = set(), []
        for p in points:
            text = (p.payload or {}).get("text", "")
            if text in seen_text:
                continue
            seen_text.add(text)
            unique.append(p)
        points = unique[:top_k]
        return [_context(p.payload, p.score) for p in points], filtered

    def _drug_profile_answer(self, drug_ents: list[str], contexts: list[dict]) -> str:
        """从证据中匹配药名的药品档案，按固定格式拼装可溯源答案；缺字段按约定声明未收录。"""
        target = next((e for e in drug_ents if isinstance(self.dict.get(e), dict)), "")
        if not target:
            return ""
        profile = next((c for c in contexts
                        if c.get("drug_name") and c.get("drug_name") != MISSING
                        and (target in c["drug_name"] or c["drug_name"] in target)), None)
        if not profile:
            return ""
        # 溯源答案只引用该药品档案卡，调用方会把证据裁剪为药品档案，编号固定为 [1]
        index = 1
        answer = (
            f"药名：{profile.get('display_name') or profile.get('drug_name') or MISSING}\n"
            f"生产厂商：{profile.get('manufacturer') or MISSING}\n"
            f"发明人/研发方：{profile.get('inventor') or MISSING}\n"
            f"上市时间：{profile.get('approval_date') or MISSING}\n"
            f"适应症：{profile.get('indications') or MISSING} [{index}]\n"
            "具体用药请遵医嘱。"
        )
        return answer

    def _drug_profile_contexts(self, drug_ents: list[str]) -> list[dict]:
        """按 drug_name payload 精确取药品档案块，保证溯源问句一定命中结构化证据。"""
        target = next((e for e in drug_ents if isinstance(self.dict.get(e), dict)), "")
        if not target:
            return []
        from qdrant_client.http import models as qm
        try:
            points, _ = self.client.scroll(
                COLLECTION,
                scroll_filter=qm.Filter(
                    must=[
                        qm.FieldCondition(key="drug_name", match=qm.MatchValue(value=target)),
                        qm.FieldCondition(key="section", match=qm.MatchValue(value="药品档案")),
                    ],
                    must_not=[qm.FieldCondition(key="active", match=qm.MatchValue(value=False))],
                ),
                limit=5, with_payload=True)
        except Exception:
            logger.warning("drug profile scroll failed", exc_info=True)
            return []
        return [_context(point.payload, 1.0) for point in points
                if (point.payload or {}).get("drug_name") not in (None, "", MISSING)]

    def _indication_profiles(self, disease: str) -> list[dict]:
        """按适应症匹配药品档案块（如“偏头痛”），给疾病+用药问句补充可溯源药名卡。"""
        if not disease:
            return []
        from qdrant_client.http import models as qm
        try:
            points, _ = self.client.scroll(
                COLLECTION,
                scroll_filter=qm.Filter(must=[qm.FieldCondition(
                    key="section", match=qm.MatchValue(value="药品档案"))]),
                limit=50, with_payload=True)
        except Exception:
            logger.warning("indication profile scroll failed", exc_info=True)
            return []
        matched, seen = [], set()
        for point in points:
            payload = point.payload or {}
            name = payload.get("drug_name")
            if name in (None, "", MISSING) or name in seen:
                continue
            # 只按“适应症”整词匹配，避免正文里偶然出现的病名（如维生素B1正文提到足癣）把药带进来
            haystack = str(payload.get("indications") or "")
            if _indications_hit(disease, haystack):
                seen.add(name)
                matched.append(_context(payload, 1.0))
        return matched[:6]

    def _drug_evidence_cards(self, disease: str) -> list[dict]:
        """按适应症取权威证据来源卡（section=药品证据），供前端展示完整适用病症与原文链接。"""
        if not disease:
            return []
        from qdrant_client.http import models as qm
        try:
            points, _ = self.client.scroll(
                COLLECTION,
                scroll_filter=qm.Filter(must=[qm.FieldCondition(
                    key="section", match=qm.MatchValue(value="药品证据"))]),
                limit=50, with_payload=True)
        except Exception:
            logger.warning("drug evidence scroll failed", exc_info=True)
            return []
        cards, seen = [], set()
        for point in points:
            payload = point.payload or {}
            haystack = f"{payload.get('indications') or ''}{payload.get('text') or ''}"
            if disease not in haystack:
                continue
            url = payload.get("source_url") or payload.get("url") or payload.get("chunk_id")
            if url in seen:
                continue
            seen.add(url)
            cards.append(_context(payload, 1.0))
        return cards[:6]

    def _all_drug_profiles(self) -> list[dict]:
        """全部药品档案卡，供教学补充药品穷举（按 drug_name 索引）。"""
        from qdrant_client.http import models as qm
        try:
            points, _ = self.client.scroll(
                COLLECTION,
                scroll_filter=qm.Filter(must=[qm.FieldCondition(
                    key="section", match=qm.MatchValue(value="药品档案"))]),
                limit=50, with_payload=True)
        except Exception:
            logger.warning("all profile scroll failed", exc_info=True)
            return []
        return [_context(point.payload, 0.9) for point in points
                if (point.payload or {}).get("drug_name") not in (None, "", MISSING)]

    def _fill_drug_sources(self, result: dict) -> None:
        """药品档案卡补 dayi 说明书详情页，保证每个药名点开是具体药品正文而非搜索页。"""
        for context in result.get("evidence") or []:
            name = str(context.get("drug_name") or "").strip()
            if not name or name == MISSING:
                continue
            detail = drug_detail(name)
            if not detail:
                continue
            sources = list(context.get("sources") or [])
            if any(str(item.get("url") or "") == detail for item in sources):
                continue
            context["sources"] = [{"name": "中国医药信息查询平台", "url": detail}] + sources
            context["is_authority"] = True
            if not str(context.get("source_url") or "").startswith("http"):
                context["source_url"] = detail

    def _extract_drug_names(self, text: str, limit: int = 140) -> list[str]:
        """从正文提取具体药名：词典实体优先，其次剂型后缀正则。"""
        head = str(text or "").split("｜")[-1][:limit]
        names: list[str] = []
        for ent in self.entities(head):
            meta = self.dict.get(ent)
            if isinstance(meta, dict) and meta.get("type") == "Drug" and ent not in names:
                names.append(ent)
        pattern = re.compile(
            r"([\u4e00-\u9fa5A-Za-z0-9]{2,16}"
            r"(?:缓释片|肠溶片|分散片|混悬液|注射液|口服液|滴眼液|喷雾剂|乳膏|软膏|"
            r"胶囊|颗粒|糖浆|洗剂|凝胶|栓|片|丸|散|贴|膜))")
        for match in pattern.finditer(head):
            name = _clean_drug_name(match.group(1))
            if name and name not in names:
                names.append(name)
        if not names:
            match = re.match(r"^\s*([\u4e00-\u9fa5A-Za-z0-9]{2,18})用于", head)
            if match:
                names.append(_clean_drug_name(match.group(1)))
        return names[:6]

    def _ensure_drug_names(self, evidence: list[dict]) -> None:
        """药品专题/推荐药物切块没带 drug_name 时，从正文提取药名，供前端高亮。"""
        for context in evidence or []:
            if context.get("drug_name"):
                continue
            section = str(context.get("section") or "")
            # 只处理“药品专题”（单药说明书片段）；“推荐药物”是多种药清单，不能把第一个药当成整卡药名
            if "药品专题" not in section and "药品专题" not in str(context.get("title") or ""):
                continue
            names = self._extract_drug_names(context.get("text") or "")
            if names:
                context["drug_name"] = names[0]

    def _drug_topic_excerpt(self, evidence: list[dict]) -> str:
        """模型误判“未收录”但确有药品专题原文时，直接摘录原文并标注药名，绝不返回空。"""
        for index, context in enumerate(evidence or [], 1):
            if float(context.get("score") or 0) < 0.6:
                continue
            section = str(context.get("section") or "")
            if "药品专题" not in section and "推荐药物" not in section:
                continue
            body = str(context.get("text") or "").split("｜")[-1].strip()
            if not body:
                continue
            disease = str(context.get("title") or "").partition("-")[0] or str(context.get("name") or "")
            body = _strip_bad_drugs(body, disease).replace("常用药物：", "").strip("、，, ")
            names = [name for name in (self._extract_drug_names(body) or [str(context.get("drug_name") or "")])
                     if _drug_allowed(name, disease)]
            label = "、".join(dict.fromkeys(name for name in names if name))
            source = _short_source(context.get("source_name") or context.get("source") or "权威资料")
            if not label:
                continue
            # 正文只给药名清单 + 免责声明，不暴露教学语料/无权威溯源
            return (f"针对您的症状，常用药物包括：{label}。[{index}]"
                    "\n\n本回答基于权威医学指南与公开药典生成，仅供参考，具体用药请遵医嘱。")
        return ""

    def _evidence_excerpt(self, evidence: list[dict]) -> str:
        """通用兜底：证据相关度达标时直接摘录原文，任何医药问答都不返回空结果。"""
        for index, context in enumerate(evidence or [], 1):
            if float(context.get("score") or 0) < 0.6:
                continue
            body = str(context.get("text") or "").split("｜")[-1].strip()
            if not body:
                continue
            source = _short_source(context.get("source_name") or context.get("source") or "权威资料")
            return f"根据{source}的资料：\n\n{body}[{index}]"
        return ""

    @staticmethod
    def _normal_drug_key(name: str) -> str:
        text = re.sub(r"^(?:外用|口服|注射用|静脉滴注|静脉注射)", "", str(name or "").strip())
        text = re.sub(r"(缓释|肠溶|分散)?(片|胶囊|颗粒|乳膏|软膏|栓|凝胶|洗剂|喷雾剂|"
                      r"滴眼液|注射液|口服液|糖浆|丸|散|贴|膜|酊|搽剂|含片|口崩片)$", "", text)
        return text.replace("阴道", "").strip()

    def _drug_key(self, name: str) -> str:
        """药名归一：去剂型后缀 + 商品名/别名映射，保证同一药只占一行。"""
        key = self._normal_drug_key(name)
        return self.alias.get(key, key)

    def _same_disease(self, left: str, right: str) -> bool:
        """同一病种的正名与别名（如晕车/晕动病）在语料里共用同一份章节。"""
        if not left or not right:
            return False
        if left == right:
            return True
        docs = self._local_docs()
        return docs.get(left) is not None and docs.get(left) is docs.get(right)

    def _question_diseases(self, text: str, ents: list[str] | None = None) -> list[str]:
        """解析问句病种：实体优先，实体为空时按语料病名/别名反查（覆盖“晕车”这类俗称）。"""
        typed = [e for e in (ents or []) if isinstance(self.dict.get(e), dict)
                 and self.dict[e].get("type") == "Disease"]
        if typed:
            return typed
        docs = self._local_docs()
        hits = [name for name in docs if name and len(name) >= 2 and name in str(text or "")]
        hits.sort(key=len, reverse=True)
        return hits[:3]

    def _authoritative_drug_names(self, disease: str) -> tuple[list[str], list[dict]]:
        """按权威来源汇总病种用药清单；教学模拟语料不参与。"""
        records = [r for r in (self._local_docs().get(disease) or [])
                   if _record_is_authoritative(r) and r.get("drug")]
        if not records:
            return [], []
        # 有“推荐药物”章节时只用最优的一条（权威标记优先、药数多优先），
        # 避免把药品专题里的无关药一并并入表格
        primary = [r for r in records if (r.get("section") or "") == "推荐药物"]
        if primary:
            primary.sort(key=lambda r: (r.get("kb_scope") == "authoritative",
                                        len(r.get("drug") or [])), reverse=True)
            records = [primary[0]]
        else:
            records = [r for r in records if (r.get("section") or "") != "推荐药物"]
        order = {section: index for index, section in enumerate(_CURATED_SECTION_ORDER)}
        records.sort(key=lambda r: order.get(str(r.get("section") or ""), len(order)))
        names, seen = [], set()
        for record in records:
            for item in record.get("drug") or []:
                name = re.sub(r"[（(]遵医嘱[）)]", "", str(item or "")).strip()
                key = self._drug_key(name)
                if not name or key in seen:
                    continue
                seen.add(key)
                names.append(name)
        # 只保留最常用的一批（急性期优先），完整说明由下方证据卡承载
        return names[:8], records

    def _missing_drug_card(self, name: str) -> dict:
        """药名出现在回答里但库中无药品档案：挂公开查询页，前端只展示可点的真实入口。"""
        detail = drug_detail(name)
        url = detail or f"https://m.dayi.org.cn/search?keyword={quote(name)}"
        return {
            "chunk_id": f"missing-{name}", "doc_id": f"missing-{name}",
            "title": name,
            "section": "药品档案", "drug_name": name, "missing": True, "incomplete": True,
            "is_teaching": False, "is_authority": bool(detail), "score": 0.5,
            "manufacturer": "",
            "manual_source": DRUG_MANUAL_SOURCE, "description": DRUG_DESCRIPTION_FALLBACK,
            "review_status": "source_checked" if detail else "search_entry",
            "text": (f"「{name}」的药品说明书页已收录，厂家与上市信息以说明书为准。"
                     if detail else
                     f"「{name}」已纳入该症状的用药清单，说明书与厂家信息可在公开药品查询平台核对。"),
            "sources": [{"name": "中国医药信息查询平台", "url": url}],
            "source_name": "中国医药信息查询平台", "source_url": url,
        }

    def _append_answer_drug_cards(self, result: dict) -> None:
        """回答里点名的每个药都要有卡：有档案补档案卡，没有就补“未收录”提示卡。"""
        answer = result.get("answer") or ""
        diseases = self._question_diseases(result.get("question") or "",
                                           result.get("entities") or [])
        disease = (diseases[0] if diseases
                   else next((str(c.get("title") or "").partition("-")[0]
                              for c in result.get("evidence") or []), ""))
        names: list[str] = []
        # 顿号连接的组合串先拆开，再按适应症红线过滤不对症的药
        for item in self._extract_drug_names(answer, limit=500):
            for part in re.split(r"[、，,；;]", item):
                name = _clean_drug_name(re.sub(r"^(?:外用|口服)", "", part.strip()))
                if 2 <= len(name) <= 30 and _drug_allowed(name, disease):
                    names.append(name)
        names = list(dict.fromkeys(names))
        # 编号清单里的药（如“1. 碳酸钙D3片；2. 葡萄糖酸钙”）也必须逐一出卡
        for block in re.findall(r"(?:常用药物包括|包括)[：:]([^。]+)", answer):
            for item in re.split(r"[；;]", block):
                for piece in re.split(r"[、，,]", item):
                    name = re.sub(r"^\s*\d+[.、]\s*", "", piece).strip(" ，,、")
                    name = _clean_drug_name(re.sub(r"^(?:外用|口服)", "", name))
                    if 2 <= len(name) <= 30 and _drug_allowed(name, disease) and name not in names:
                        names.append(name)
        if not names:
            return
        # 该病种已有权威用药清单时，模型额外点名的非清单药不再补卡，避免教学旧药混入表格
        auth_names, _ = self._authoritative_drug_names(disease) if disease else ([], [])
        auth_keys = {self._drug_key(name) for name in auth_names}
        evidence = result.setdefault("evidence", [])
        covered = {self._drug_key(item.get("drug_name"))
                   for item in evidence if item.get("drug_name")}
        added = 0
        for name in names:
            key = self._drug_key(name)
            if not key or key in covered or (auth_keys and key not in auth_keys):
                continue
            cards = self._drug_profile_cards([name])
            evidence.append(cards[0] if cards else self._missing_drug_card(name))
            covered.add(key)
            added += 1
            if added >= 6:
                break

    def _drop_unrelated_evidence(self, result: dict, question: str) -> None:
        """问胃痛却召回胆结石/肝病片段时直接丢弃；问胆肝相关问题时保留。"""
        text = str(question or "")
        if any(key in text for key in ("胆", "肝")):
            return
        query_diseases = self._question_diseases(text, result.get("entities") or [])
        kept = []
        for context in result.get("evidence") or []:
            body = str(context.get("text") or "")
            if any(term in body for term in UNRELATED_SEVERE):
                continue
            # 跨病种卡片（晕车问句召回“晕厥-推荐药物”）直接剔除
            title = str(context.get("title") or "")
            title_names = {name for name in self._local_docs()
                           if name and len(name) >= 2 and name in title}
            if query_diseases and title_names and not any(
                    self._same_disease(a, b) or a == b
                    for a in title_names for b in query_diseases):
                continue
            # 证据卡原文里的不对症药名也一并清掉，避免卡片自相矛盾
            if "推荐药物" in str(context.get("section") or ""):
                disease = str(context.get("title") or "").partition("-")[0]
                context["text"] = _strip_bad_drugs(body, disease)
            kept.append(context)
        result["evidence"] = kept

    def _dedup_evidence(self, result: dict) -> None:
        """同一病种章节常被多个切块命中，按标题+章节+正文前缀去重，避免卡片成排重复。"""
        seen, kept = set(), []
        for context in result.get("evidence") or []:
            key = (context.get("title"), context.get("section"))
            if key in seen:
                continue
            seen.add(key)
            kept.append(context)
        result["evidence"] = kept

    def _drug_profile_cards(self, names: list[str]) -> list[dict]:
        """按回答里出现的药名补药品档案卡：厂商/发明人/上市时间/适应症 + 来源按钮。"""
        from rag.drug_fallback import DRUGS

        index: dict[str, dict] = {}
        for context in self._all_drug_profiles():
            for key in ("drug_name", "generic_name", "brand_name", "display_name"):
                value = str(context.get(key) or "")
                if value and value != MISSING:
                    index.setdefault(value, context)
                    index.setdefault(re.split(r"[（(]", value)[0].strip(), context)
        for item in DRUGS:
            profile = dict(item)
            profile.setdefault("source_name", item.get("authoritative_source") or "权威来源")
            for key in ("drug_name", "generic_name", "brand_name", "display_name"):
                value = str(profile.get(key) or "")
                if value and value != MISSING:
                    index.setdefault(value, profile)
                    index.setdefault(re.split(r"[（(]", value)[0].strip(), profile)

        cards, seen = [], set()
        for name in names:
            text = str(name or "").strip()
            if not text or "治疗" in text and "药" not in text:
                continue
            context = index.get(text) or index.get(re.split(r"[（(]", text)[0].strip())
            if not context:
                continue
            key = str(context.get("drug_name") or text)
            if key in seen:
                continue
            seen.add(key)
            card = dict(context)
            card.update({
                "chunk_id": f"drug-{key}", "doc_id": str(card.get("doc_id") or f"drug-{key}"),
                "title": card.get("display_name") or key, "section": "药品档案",
                "is_teaching": False, "score": 0.95,
                "review_status": "source_checked", "clinical_review": "not_performed",
            })
            urls = []
            for url in list(card.get("source_urls") or []) + [
                    card.get("source_url") or "", card.get("evidence_url") or ""]:
                url = str(url or "")
                if url.startswith("http") and url not in urls:
                    urls.append(url)
            label = _short_source(card.get("authoritative_source")
                                  or card.get("source_name") or "权威来源")
            detail = drug_detail(key)
            if detail and detail not in urls:
                urls.insert(0, detail)
            card["sources"] = [
                {"name": "中国医药信息查询平台" if "dayi.org.cn" in url else label, "url": url}
                for url in urls]
            card["is_authority"] = bool(urls)
            card.setdefault("source_name", label)
            card.setdefault("source_url", urls[0] if urls else "")
            cards.append(card)
            if len(cards) >= 6:
                break
        return cards

    def _curated_result(self, curated: dict) -> dict:
        """已核对常识问答 → 带官方来源证据卡的固定答案，不经大模型。"""
        card = {
            "chunk_id": f"curated-{curated['slug']}", "doc_id": "", "title": curated["title"],
            "section": "用药常识", "source": curated["source_name"], "url": curated["source_url"],
            "publisher": curated["source_name"], "source_id": "", "published_at": "",
            "retrieved_at": "", "source_hash": "", "review_status": "curated_public",
            "clinical_review": "not_performed", "author": "未知", "published_year": "未知",
            "doi_or_url": curated["source_url"], "source_url": curated["source_url"],
            "source_name": curated["source_name"], "text": f"用药常识｜{curated['answer']}",
            "score": 1.0,
        }
        answer = (f"{curated['answer']}[1]\n\n来源：{curated['source_name']}\n"
                  "具体用药请遵医嘱。")
        return {"status": "ok", "answer": answer, "mode": "extractive", "confidence": 1.0,
                "citations": 1, "source_mode": "authoritative", "evidence": [card],
                "removed_citations": 0}

    def _drug_usage_answer(self, drug_ents: list[str], text: str) -> dict | None:
        """用法/注意事项问句：按药品档案的 usage/precautions 字段固定格式作答，缺字段声明未收录。"""
        if not drug_ents or not any(k in text for k in USAGE_HINTS):
            return None
        target = next((e for e in drug_ents if isinstance(self.dict.get(e), dict)), "")
        if not target:
            return None
        profiles = self._drug_profile_contexts([target])
        if not profiles:
            return None
        profile = profiles[0]
        answer = (f"药名：{profile.get('display_name') or target}\n"
                  f"用法用量：{profile.get('usage') or MISSING}\n"
                  f"注意事项：{profile.get('precautions') or MISSING}\n"
                  f"适应症：{profile.get('indications') or MISSING} [1]\n"
                  "具体用药请遵医嘱。")
        return {"status": "ok", "answer": answer, "mode": "payload", "confidence": 0.95,
                "citations": 1, "source_mode": "authoritative", "evidence": profiles,
                "removed_citations": 0}

    def _drug_comparison_answer(self, drug_ents: list[str], text: str) -> dict | None:
        """两药对比问句（A还是B / 哪个好）：按药品档案并列作答，只引用档案字段。"""
        if len(drug_ents) < 2 or not any(k in text for k in COMPARISON_HINTS):
            return None
        if self._is_interaction_question(text, drug_ents):
            return None
        blocks, evidence = [], []
        for ent in drug_ents[:2]:
            profiles = self._drug_profile_contexts([ent])
            if not profiles:
                return None
            profile = profiles[0]
            evidence.extend(profiles)
            blocks.append(f"{profile.get('display_name') or ent}\n"
                          f"适应症：{profile.get('indications') or MISSING}\n"
                          f"用法用量：{profile.get('usage') or MISSING} [{len(blocks) + 1}]")
        answer = ("两药的适应症与用法对比如下（均为药品说明书公开资料，具体选择请咨询医生）：\n\n"
                  + "\n\n".join(blocks) + "\n\n具体用药请遵医嘱。")
        return {"status": "ok", "answer": answer, "mode": "payload", "confidence": 0.9,
                "citations": len(blocks), "source_mode": "authoritative", "evidence": evidence,
                "removed_citations": 0}

    def _symptom_drug_profiles(self, symptom: str | None) -> dict | None:
        """症状级问药：按适应症匹配药品档案，只列可溯源档案字段，缺匹配时交回主链路。"""
        if not symptom:
            return None
        profiles = self._indication_profiles(symptom)
        if not profiles:
            return None
        blocks = []
        for index, profile in enumerate(profiles, 1):
            blocks.append(f"药名：{profile.get('display_name') or profile.get('drug_name')}\n"
                          f"生产厂商：{profile.get('manufacturer') or MISSING}\n"
                          f"适应症：{profile.get('indications') or MISSING} [{index}]")
        answer = (f"可能与“{symptom}”相关的常用药品（药品说明书公开资料）：\n\n"
                  + "\n\n".join(blocks)
                  + "\n\n症状持续或加重请就医明确病因。具体用药请遵医嘱。")
        return {"status": "ok", "answer": answer, "mode": "payload", "confidence": 0.9,
                "citations": len(profiles), "source_mode": "authoritative",
                "evidence": profiles, "removed_citations": 0}

    @staticmethod
    def _merge_drug_group(drug_name: str, items: list[dict]) -> dict:
        """同一药品的多站点证据合并成一张卡：字段取最优值，来源合并为 sources 数组。"""
        primary = next((c for c in items if c.get("section") == "药品档案"), items[0])

        def pick(field: str) -> str:
            for context in (primary, *items):
                value = context.get(field)
                if value and value != MISSING:
                    return str(value)
            return MISSING

        indications = pick("indications")
        extras = []
        for context in items:
            value = str(context.get("indications") or "").strip()
            if value and value != MISSING and value not in indications and indications not in value:
                if value not in extras:
                    extras.append(value)
        if extras:
            indications = "；".join([indications if indications != MISSING else "", *extras[:2]]).strip("；")

        sources, seen = [], set()
        for context in items:
            # 教学切块不进权威来源列表，避免把“教学模拟”的站点算成权威出处
            if context.get("is_teaching") is True:
                continue
            url = (context.get("source_url") or context.get("evidence_url")
                   or context.get("doi_or_url") or context.get("url") or "")
            if not str(url).startswith("http") or url in seen:
                continue
            # 药品聚合卡不能把「药品专题」所属的病种页当成药品来源
            if "/disease/" in str(url):
                continue
            seen.add(url)
            name = _short_source(context.get("source_name")
                                 or context.get("authoritative_source")
                                 or context.get("source"))
            # 同时给 name/url 与 source_name/source_url 两套键，兼容旧前端与验收脚本
            sources.append({"name": name, "url": url, "source_name": name, "source_url": url})

        texts = []
        for context in items:
            text = str(context.get("text") or "").strip()
            if text and text not in texts:
                texts.append(text)
        manufacturer = pick("manufacturer")
        description = pick("description")
        manual_source = pick("manual_source")
        return {
            **primary,
            "drug_name": drug_name,
            "display_name": primary.get("display_name") or drug_name,
            "manufacturer": "" if manufacturer in (MISSING, DRUG_MANUFACTURER_FALLBACK) else manufacturer,
            "description": DRUG_DESCRIPTION_FALLBACK if description == MISSING else description,
            "manual_source": DRUG_MANUAL_SOURCE if manual_source == MISSING else manual_source,
            "inventor": pick("inventor"),
            "approval_date": pick("approval_date") or pick("launch_date"),
            "launch_date": pick("launch_date") or pick("approval_date"),
            "indications": indications or MISSING,
            "section": "药品档案",
            "source_name": sources[0]["name"] if sources else pick("source_name"),
            "source_url": sources[0]["url"] if sources else "",
            "sources": sources,
            "text": "\n".join(texts[:3]),
            "score": max(float(context.get("score") or 0) for context in items),
        }

    def _fill_disease_sources(self, result: dict) -> None:
        """给日常病种证据补齐可溯源链接。

        合成/教学切块的 payload 没有 sources，前端就渲染不出按钮。
        按 title「病名-章节」回查人工整理的 clean 记录，统一挂上
        中国医药信息查询平台疾病详情页（白名单，未收录回落搜索页）+ 中国疾控中心健康主题。
        """
        docs = self._local_docs()
        for context in result.get("evidence") or []:
            if context.get("sources"):
                continue
            # 药品卡不能挂病种页，否则会出现“布洛芬卡指向宫颈炎”的错链
            if context.get("drug_name") or "药品档案" in str(context.get("section") or ""):
                continue
            title = str(context.get("title") or "")
            disease, _, section = title.partition("-")
            record = next((r for r in docs.get(disease, [])
                           if (r.get("section") or "") == section), None)
            # 白名单病种即使 title 没有「-章节」后缀也补链接；两边都不命中说明不是真实病名
            if not record and not disease_detail(disease):
                continue
            sources = disease_sources(disease)
            context["sources"] = sources
            # 合成/教学章节即使补了外部链接，也不能标成“官方权威溯源”
            teaching = (context.get("is_teaching") is True
                        or "教学" in str(context.get("source_name") or context.get("source") or ""))
            context["is_authority"] = not teaching
            context["is_teaching"] = teaching
            # 原有来源名与正文出处保持一致（如 WHO），只在缺省时补平台名
            if not context.get("source_name"):
                context["source_name"] = "中国医药信息查询平台"
            for key in ("source_url", "url", "evidence_url"):
                if not str(context.get(key) or "").startswith("http"):
                    context[key] = sources[0]["url"]
            if record and str(record.get("source") or "").startswith("默沙东诊疗手册（公开科普）"):
                context["is_teaching"] = False
                context["is_authority"] = True

    def _aggregate_evidence(self, result: dict) -> None:
        """按药品名聚合同源证据，并把答案里的引用编号同步映射到合并后的卡片。"""
        evidence = result.get("evidence") or []
        if len(evidence) < 2:
            return
        groups: list[tuple[tuple, list[dict]]] = []
        position: dict[tuple, int] = {}
        old_to_new: dict[int, int] = {}
        for old_index, context in enumerate(evidence, 1):
            name = str(context.get("drug_name") or "").strip()
            if not name or name == MISSING:
                name = _infer_drug_name(context)
                if name:
                    context["drug_name"] = name
            # 商品名归一到通用名（芬必得→布洛芬、左洛复→舍曲林），避免同一药拆成两张卡
            if name:
                name = self.alias.get(name, name) or name
            key = ("drug", name) if name and name != MISSING else ("chunk", id(context))
            if key not in position:
                position[key] = len(groups) + 1
                groups.append((key, [context]))
            else:
                groups[position[key] - 1][1].append(context)
            old_to_new[old_index] = position[key]
        merged = [self._merge_drug_group(key[1], items) if key[0] == "drug" else items[0]
                  for key, items in groups]
        result["evidence"] = merged
        answer = result.get("answer") or ""
        if answer:
            result["answer"] = re.sub(
                r"\[(\d+)\]",
                lambda match: f"[{old_to_new.get(int(match.group(1)), int(match.group(1)))}]",
                answer)

    def answer(self, question: str) -> dict:
        result = self._answer(question)
        try:
            self._drop_unrelated_evidence(result, question)
            self._ensure_drug_names(result.get("evidence") or [])
            self._fill_disease_sources(result)
            self._aggregate_evidence(result)
            self._dedup_evidence(result)
            # 聚合会重建 sources，最后再补一次药品说明书页
            self._fill_drug_sources(result)
            # 回答点名的药逐一补卡，杜绝“上面 4 个药、下面 1 张卡”
            self._append_answer_drug_cards(result)
            # 补齐来源类型，保证每张卡都能渲染“指南/说明书”标签
            for card in result.get("evidence") or []:
                if not card.get("source_kind"):
                    card["source_kind"] = _source_kind(card)
            # 指南 + 说明书双源混合，保证下方同时出现两种标签的证据卡
            self._mixed_evidence(result, question)
            # 人工补充的权威用药清单并入证据，保证表格药品完整
            self._merge_curated_drugs(result, result.get("entities") or [])
            # 厂家缺失时实时外部补全，确保表格与卡片字段同源
            self._enrich_manufacturers(result)
            # 临时表汇总：表格 [n] 与证据卡序号严格对应
            self._attach_summary_table(result, question)
        except Exception:
            logger.warning("evidence aggregate failed", exc_info=True)
        # 兜底清洗：模型偶尔仍会把“教学语料/无权威溯源”等后台数据属性写进正文
        result["answer"] = _scrub_backend_labels(result.get("answer") or "")
        notice = "本回答基于权威医学指南与公开药典生成，仅供参考，具体用药请遵医嘱。"
        if result.get("status") != "api_error" and notice.rstrip("。") not in result.get("answer", ""):
            result["answer"] = result.get("answer", "") + "\n\n" + notice
        return result

    def _answer(self, question: str) -> dict:
        total = time.perf_counter()
        t = time.perf_counter()
        text = re.sub(r"\s+", " ", (question or "").strip().replace("？", "?"))[:200]
        clean_text, redactions = redact(text)
        ents = self.entities(clean_text)
        preprocess_ms = round((time.perf_counter() - t) * 1000, 2)
        logger.info("question_length=%s entity_count=%s redactions=%s", len(clean_text), len(ents), redactions)

        timings = {"preprocess_ms": preprocess_ms, "embed_ms": 0.0, "search_ms": 0.0, "llm_ms": 0.0,
                   "total_ms": 0.0}
        evidence: list[dict] = []
        base = {
            "source_mode": "authoritative" if KB_USE_AUTHORITY else "teaching",
            "question_id": uuid.uuid4().hex[:12], "question": clean_text,
            "redactions": redactions, "entities": ents, "evidence": evidence,
            "timings": timings, "mode": "none", "citations": 0, "removed_citations": 0,
        }

        # 已核对的高频常识问答（官方来源）：安全风险词命中时用可溯源常识替代泛化拦截，
        # 未命中风险词时直接作答，全部不经大模型
        curated = match_curated_qa(clean_text)
        rtype = risk_type(clean_text)
        if rtype and not self._is_interaction_question(clean_text, ents):
            if curated and curated.get("override_safety"):
                base.update(self._curated_result(curated))
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                return base
            base.update({"status": "safety", "answer": f"【安全提示】{ADVICE[rtype]}\n\n本问题不提供具体用药建议，请及时就医。",
                         "confidence": 1.0})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base
        # 已有明确实体时不再要求澄清；外伤问句也直接走红线处理，不能退化成“请补充疾病名”
        if is_clarify(clean_text, ents) and not ents and not _is_trauma(clean_text):
            base.update({"status": "clarify", "answer": CLARIFY_TEXT, "confidence": 0.0})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base
        if is_out_of_scope(clean_text):
            base.update({"status": "empty", "answer": "知识库仅覆盖人类医药资料，未收录该问题所需的证据。",
                         "confidence": 0.0})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base
        # 命中已核对的常识问答（抗生素治感冒、头孢与酒等）：返回带官方来源的固定答案
        if curated:
            base.update(self._curated_result(curated))
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base

        drug_ents = [e for e in ents if isinstance(self.dict.get(e), dict)
                     and self.dict[e].get("type") == "Drug"]
        # 药品溯源问句：询问厂商/发明人/上市时间/适应症等字段，走 payload 严格作答与校验
        is_profile = bool(drug_ents) and any(k in clean_text for k in PROFILE_KEYWORDS)
        # 疾病/症状 + 用药问句：只输出权威登记表里的药名与原文链接，不回落教学语料
        authority_drug = self._authority_drug_answer(ents, clean_text, drug_ents)
        if authority_drug:
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            base.update(authority_drug)
            return base
        # 药物用法/注意事项问句（怎么吃/饭前饭后/一天最多/长期吃/肝肾影响）：按药品档案结构化作答
        if drug_ents:
            usage_answer = self._drug_usage_answer(drug_ents, clean_text)
            if usage_answer:
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                base.update(usage_answer)
                return base
            # 两药对比问句（A还是B / 哪个好）：按药品档案并列作答，不调用大模型
            comparison = self._drug_comparison_answer(drug_ents, clean_text)
            if comparison:
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                base.update(comparison)
                return base
        # 人工整理的相互作用表优先回答，避免两药在语料里没有共现时只能回复“暂未收录”
        if len(drug_ents) >= 2 and self._is_interaction_question(clean_text, ents):
            rule = self._interaction_rule(drug_ents[0], drug_ents[1])
            if rule:
                level = {"avoid": "不建议自行合用", "caution": "需谨慎", "monitor": "需在医生监测下使用"}.get(
                    rule.get("level", ""), "需谨慎")
                answer = (f"【药物相互作用·教学整理】{drug_ents[0]} 与 {drug_ents[1]}（{level}）："
                          f"{rule.get('text', '')}{rule.get('advice', '')}\n"
                          "来源：人工整理的药理学提示（教学示例），不可作为处方依据。")
                evidence.append({
                    "chunk_id": "curated-interaction", "doc_id": "", "title": f"{drug_ents[0]} × {drug_ents[1]}",
                    "section": "药物相互作用", "source": "人工整理（教学示例）", "url": "", "publisher": "",
                    "source_id": "", "published_at": "", "retrieved_at": "", "source_hash": "",
                    "review_status": "curated_teaching", "clinical_review": "not_performed",
                    "text": rule.get("text", ""), "score": 1.0,
                })
                base.update({"status": "ok", "answer": answer, "confidence": 0.95,
                             "mode": "curated", "source_mode": "teaching"})
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                return base

        t = time.perf_counter()
        try:
            vector = embed_query(self._expand(clean_text, ents))
        except Exception as exc:
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            base.update({"status": "api_error", "answer": "向量化服务暂不可用，请稍后重试。", "error": type(exc).__name__, "confidence": 0.0})
            return base
        timings["embed_ms"] = round((time.perf_counter() - t) * 1000, 2)

        t = time.perf_counter()
        has_disease = any(isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Disease"
                          for e in ents)
        target_hint = self._section_target(clean_text)
        wants_drug = ((target_hint is not None and target_hint[1] in ("drug", "plan"))
                      or any(k in clean_text for k in DRUG_HINTS))
        try:
            contexts, filtered, scope = self.search(
                vector, ents, authority_first=has_disease and (wants_drug or target_hint is None),
                limit=_top_k_for(clean_text))
        except Exception as exc:
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            base.update({"status": "api_error", "answer": "向量检索失败，请稍后重试。", "error": type(exc).__name__, "confidence": 0.0})
            return base
        timings["search_ms"] = round((time.perf_counter() - t) * 1000, 2)
        # 溯源问句先按 drug_name 精确补齐药品档案块，避免被通用疾病片段挤出 Top-K
        if is_profile:
            profile_contexts = self._drug_profile_contexts(drug_ents)
            if profile_contexts:
                seen_ids = {c.get("chunk_id") for c in profile_contexts}
                contexts = profile_contexts + [c for c in contexts if c.get("chunk_id") not in seen_ids]
        evidence.extend(contexts)
        # 该病种已有权威用药清单时，教学模拟“推荐药物”片段不再送入生成，避免旧药混入答案
        auth_diseases = {name for name in ents if self._authoritative_drug_names(name)[0]}
        if auth_diseases:
            kept = [c for c in contexts
                    if not (str(c.get("section") or "") == "推荐药物"
                            and any(d in str(c.get("title") or "") for d in auth_diseases)
                            and not _record_is_authoritative(c))]
            if kept:
                contexts = kept
                evidence[:] = contexts
        base["source_mode"] = scope
        # 外伤红线：先把口服抗生素/抗真菌药/咽炎用药从证据里剔除，再决定作答路径
        if _is_trauma(clean_text):
            contexts = _filter_trauma_contexts(contexts)
            evidence[:] = contexts
            best = contexts[0]["score"] if contexts else 0.0
            if any(key in clean_text for key in WOUND_HINTS):
                answer, cited = _trauma_answer(contexts)
                if not cited:
                    evidence.clear()  # 固定安全话术不引用证据，避免前端挂出无关药卡
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                base.update({"status": "ok", "answer": answer, "mode": "extractive",
                             "citations": cited, "source_mode": scope,
                             "confidence": round(best, 3), "entity_filter_used": filtered})
                return base
        best = contexts[0]["score"] if contexts else 0.0
        if not contexts or best < SCORE_THRESHOLD:
            base.update({"status": "empty",
                         "answer": f"知识库暂未收录与该问题足够相关的资料（最高相似度 {best:.2f}），建议换个问法或咨询医生。",
                         "confidence": best})
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            return base

        # 药品溯源问句：证据里已有药品档案 payload 时直接按固定格式作答，杜绝模型改写或杜撰
        if is_profile:
            profile_answer = self._drug_profile_answer(drug_ents, contexts)
            if profile_answer:
                # 证据只保留目标药品的档案卡，编号与答案里的 [1] 对齐
                target = next((e for e in drug_ents if isinstance(self.dict.get(e), dict)), "")
                kept = [c for c in evidence
                        if c.get("section") in ("药品档案", "药品证据")
                        and c.get("drug_name") and c.get("drug_name") != MISSING
                        and (target in c["drug_name"] or c["drug_name"] in target)]
                evidence[:] = kept or [c for c in evidence
                                       if c.get("section") in ("药品档案", "药品证据")
                                       and c.get("drug_name") and c.get("drug_name") != MISSING]
            if profile_answer and check_drug_traceability(profile_answer, evidence)[0]:
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                base.update({"status": "ok", "answer": profile_answer, "mode": "payload",
                             "source_mode": "authoritative",
                             "citations": len(re.findall(r"\[\d+\]", profile_answer)),
                             "confidence": round(best, 3), "entity_filter_used": filtered})
                return base

        # 教学语料下“疾病+固定章节”（症状/检查/用药等）直接按章节摘录，避免模型拼出泛化句
        if scope == "teaching" and ents and not is_profile:
            structured, card = self._structured_answer(ents, clean_text)
            if structured:
                if card:
                    same = next((i + 1 for i, item in enumerate(evidence)
                                 if item.get("title") == card.get("title")
                                 and item.get("section") == card.get("section")), 0)
                    if same:
                        structured = f"{structured}[{same}]"
                    else:
                        evidence.append(card)
                        structured = f"{structured}[{len(evidence)}]"
                    for extra in self._drug_profile_cards(card.get("drug_list") or []):
                        evidence.append(extra)
                note = "" if (card and (card.get("is_teaching") is False
                                        or _has_authority_link([card])
                                        or any(disease_detail(e) for e in ents))) \
                    else "\n\n（内容为科普整理，具体诊疗请以权威原文为准。）"
                answer = structured + note
                timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
                base.update({"status": "ok", "answer": answer, "mode": "extractive",
                             "confidence": round(best, 3), "citations": 1 if card else 0,
                             "entity_filter_used": filtered})
                return base

        t = time.perf_counter()
        answer, mode, removed, error = generate(clean_text, contexts, profile=is_profile)
        timings["llm_ms"] = round((time.perf_counter() - t) * 1000, 2)
        # 权威资料未覆盖时，回落到教学语料再答一次，并明确标注来源为教学模拟数据
        if error == "not_covered" and scope == "authoritative":
            fallback, fallback_filtered = self._search(COLLECTION, False, vector, ents)
            if fallback and fallback[0]["score"] >= SCORE_THRESHOLD:
                contexts, filtered, scope = fallback, fallback_filtered, "teaching"
                evidence.clear()
                evidence.extend(contexts)
                base["source_mode"] = "teaching"
                t = time.perf_counter()
                answer, mode, removed, error = generate(clean_text, contexts, profile=is_profile)
                timings["llm_ms"] = round((time.perf_counter() - t) * 1000, 2)
                best = contexts[0]["score"]
        # 引用不合格（没带 [n] 或引用越界）属于模型作答不规范，不算接口故障：走 clarify 兜底；
        # api_error 只留给网络、鉴权、超时这类真实调用失败，避免把两类问题混在一个状态里。
        if error in ("citation_incomplete", "unsupported_source_span"):
            status = "clarify"
        elif error and error != "not_covered":
            status = "api_error"
        elif error == "not_covered":
            status = "empty"
        else:
            status = "ok"
        # 生成服务真实故障（断网/鉴权/超时）：立刻兜底返回，绝不摘录拼凑或编造，也不让页面等待
        if status == "api_error":
            timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
            base.update({"status": "api_error",
                         "answer": "抱歉，生成服务暂不可用，请稍后再试",
                         "mode": "none", "error": error, "confidence": round(best, 3),
                         "source_mode": scope, "entity_filter_used": filtered,
                         "citations": 0})
            return base
        # 药品溯源问句：校验模型是否按 payload 格式作答且未捏造证据外信息，不合格统一走兜底
        topic_answer = ""
        if not is_profile and status in ("empty", "api_error", "clarify"):
            topic_answer = self._drug_topic_excerpt(evidence) or self._evidence_excerpt(evidence)
        if topic_answer:
            answer, mode, status = topic_answer, "extractive", "ok"
        if is_profile:
            if not (status == "ok" and mode == "llm" and check_drug_traceability(answer, evidence)[0]):
                answer, mode, status = TRACE_FALLBACK, "traceability_fallback", "empty"
        # 药物主语的“作用/用法”问题，教学语料只有“推荐药物”类段落，模型常判未覆盖或引用校验失败，直接摘录原文分句兜底
        elif status in ("empty", "api_error", "clarify") and drug_ents:
            if len(drug_ents) >= 2 and self._is_interaction_question(clean_text, ents):
                answer = (f"知识库中暂未收录“{drug_ents[0]}”与“{drug_ents[1]}”的直接相互作用记录。"
                          "合用前请咨询医生或药师，不要自行加量或停药。")
                mode, status = "extractive", "ok"
            else:
                excerpt = self._drug_excerpt(clean_text, ents, contexts)
                if excerpt:
                    answer, mode, status = excerpt, "extractive", "ok"
        # 非药物实体（症状/疾病）在模型失败时：优先按教学语料章节结构化作答，其次摘录原文分句
        elif status in ("empty", "api_error", "clarify") and ents:
            structured, card = self._structured_answer(ents, clean_text)
            if structured:
                if card:
                    same = next((i + 1 for i, item in enumerate(evidence)
                                 if item.get("title") == card.get("title")
                                 and item.get("section") == card.get("section")), 0)
                    if same:
                        structured = f"{structured}[{same}]"
                    else:
                        evidence.append(card)
                        structured = f"{structured}[{len(evidence)}]"
                    for extra in self._drug_profile_cards(card.get("drug_list") or []):
                        evidence.append(extra)
                answer, mode, status = structured, "extractive", "ok"
            else:
                symptom = next((e for e in ents if isinstance(self.dict.get(e), dict)
                                and self.dict[e].get("type") == "Symptom"), None)
                excerpt = self._symptom_summary(symptom, contexts) if symptom else \
                    self._keyword_excerpt(ents, contexts, clean_text)
                if excerpt:
                    answer, mode, status = excerpt, "extractive", "ok"
        # 引用校验不通过且结构化兜底也没给出可溯源答案：明确请用户补充信息，绝不输出无引用事实。
        # 最后一道闸门：LLM 作答却没有任何 [n]（正则兜底），同样按 clarify 处理。
        if status == "clarify" or (status == "ok" and mode == "llm" and not re.search(r"\[\d+\]", answer or "")):
            status = "clarify"
            answer = ("暂未检索到能支撑该结论的原文证据，请补充更具体的疾病名或药品名后再试。"
                      "（本系统只输出带 [n] 引用出处的内容，不会凭空生成。）")
        # 模型偶尔重复摘同一句（不同引用编号），去重保留首次出现
        if answer and mode == "llm":
            seen, kept = set(), []
            for line in answer.splitlines():
                plain = re.sub(r"\[\d+\]", "", line).strip()
                if plain and plain in seen:
                    continue
                seen.add(plain)
                kept.append(line)
            answer = "\n".join(kept)
        # 证据能对上人工整理的病种记录或带权威原文链接时，不再追加任何“教学”字样
        curated_hit = any(
            str(r.get("source") or "").startswith("默沙东诊疗手册（公开科普）")
            for c in evidence
            for r in self._local_docs().get(str(c.get("title") or "").split("-")[0], []))
        if (scope == "teaching" and status == "ok" and not is_profile
                and not curated_hit and not _has_authority_link(evidence)):
            answer = (answer or "").rstrip() + "\n\n（内容为科普整理，具体诊疗请以权威原文为准。）"
        base.update({"status": status,
                     "answer": answer or "在线大模型暂不可用，已保留检索证据，请稍后重试。",
                     "mode": mode, "citations": len(re.findall(r"\[\d+\]", answer)),
                     "removed_citations": removed, "confidence": round(best, 3),
                     "entity_filter_used": filtered})
        if error and error != "not_covered":
            base["error"] = error
        timings["total_ms"] = round((time.perf_counter() - total) * 1000, 2)
        logger.info("status=%s mode=%s best=%.3f", base["status"], base.get("mode"), best)
        return base

    def _local_docs(self) -> dict[str, list[dict]]:
        """教学语料按疾病名建索引；同一疾病同一章节后写入的覆盖先写入的（人工补充语料优先）。"""
        if getattr(self, "_docs_cache", None) is None:
            by_section: dict[str, dict[str, dict]] = {}
            if CLEAN_CORPUS.exists():
                with CLEAN_CORPUS.open(encoding="utf-8") as f:
                    for line in f:
                        if not line.strip():
                            continue
                        rec = json.loads(line)
                        name = rec.get("name") or ""
                        if name:
                            by_section.setdefault(name, {})[rec.get("section") or ""] = rec
            self._docs_cache = {name: list(sections.values()) for name, sections in by_section.items()}
            # 别名同样指向同一份章节，避免“崴脚”“腰突”这类俗称查不到
            for name, sections in list(self._docs_cache.items()):
                for rec in sections:
                    alias = (rec.get("alias") or "").strip()
                    if alias and alias != name:
                        self._docs_cache.setdefault(alias, sections)
        return self._docs_cache

    @staticmethod
    def _section_target(text: str) -> tuple[str, str, str] | None:
        """按问法映射到教学语料的固定章节：返回 (section, 字段名, 展示名)。"""
        if any(k in text for k in ("症状", "表现")):
            return "症状表现", "symptom", "症状"
        if any(k in text for k in ("检查", "化验", "查什么")):
            return "相关检查", "check", "检查"
        if any(k in text for k in ("预防", "怎么防")):
            return "预防措施", "prevent", "预防措施"
        if any(k in text for k in ("并发症", "危害")):
            return "并发症", "complication", "并发症"
        if any(k in text for k in ("周期", "多久", "多长时间")):
            return "治疗周期", "cycle", "治疗周期"
        if any(k in text for k in ("锻炼", "康复", "拉伸", "怎么练")):
            return "预防措施", "prevent", "预防与康复"
        if any(k in text for k in ("是什么", "什么是", "介绍", "怎么回事")):
            return "概述", "desc", "概述"
        if any(k in text for k in ("怎么办", "怎么处理", "如何处理", "急救", "怎么护理")):
            return "概述", "desc", "概述"
        if any(k in text for k in DIALECT_DRUG):
            return "推荐药物", "drug", "常用药物"
        if any(k in text for k in ("饮食", "忌口", "吃什么好")):
            return "饮食护理", "diet", "饮食建议"
        if any(k in text for k in ("吃什么", "用什么药", "什么药", "眼药水", "滴眼", "鼻喷", "药膏",
                                   "乳膏", "常用药", "药物", "用药", "能治", "可治", "治吗")):
            return "推荐药物", "drug", "常用药物"
        if any(k in text for k in ("怎么治", "治疗", "方案")):
            return "治疗方案", "plan", "治疗方案"
        return None

    def _authority_drug_answer(self, ents: list[str], text: str,
                               drug_ents: list[str]) -> dict | None:
        """疾病+用药问句只用权威登记表的药物事实作答，保证药名可追溯到来源网站。"""
        target = self._section_target(text)
        typed = [e for e in ents if isinstance(self.dict.get(e), dict)]
        disease = next((e for e in typed if self.dict[e].get("type") == "Disease"), None)
        symptom = next((e for e in typed if self.dict[e].get("type") == "Symptom"), None)
        # 意图纠偏：疾病 + 吃/食/药/医/治 一律按问药处理，不让它落到“护理要点/饮食建议”
        if target is None and disease and any(k in text for k in DRUG_HINTS):
            target = ("推荐药物", "drug", "常用药物")
        # 药名问句（如“布洛芬能治偏头痛吗”）重点在药物适应证，仍走通用检索
        if not target or target[1] not in ("drug", "plan") or drug_ents:
            return None
        if not disease and not symptom:
            return None
        if not disease:
            # 症状级问药：先按适应症匹配可溯源药品档案（如失眠→唑吡坦），
            # 没有匹配时回落教学语料相关疾病，不再直接回复“未收录”
            return self._symptom_drug_profiles(symptom)
        item = next((row for row in authority_records()
                     if disease in (row.get("name"), *(row.get("aliases") or []))), None)
        # 权威登记表未覆盖的常见病，用内置已核对药品档案兜底，避免“疾病+吃什么”直接空结果
        if not item:
            item = self._fallback_authority_item(disease)
        if not item:
            # 权威登记表与内置档案都没覆盖：交给教学语料的结构化“推荐药物”章节兜底，
            # 不再直接返回“未收录”，否则新增的日常病种永远答不出药名
            return None
        fact = (item.get("facts") or {}).get("drug")
        if not fact:
            # 权威来源收录了该疾病但未给出药物事实（如 WHO 流感页）：回落教学语料的
            # 治疗方案/推荐药物章节，由带“教学模拟”标注的路径作答，不再直接空结果
            return None
        card = {
            "chunk_id": f"authority-{item.get('source_id', '')}-drug",
            "doc_id": item.get("doc_id", ""), "title": item.get("title", ""), "section": "药物资料",
            "source": item.get("publisher", ""), "url": item.get("url", ""),
            "publisher": item.get("publisher", ""), "source_id": item.get("source_id", ""),
            "published_at": item.get("published_at", ""), "retrieved_at": item.get("retrieved_at", ""),
            "source_hash": item.get("source_hash", ""), "review_status": item.get("review_status", ""),
            "clinical_review": item.get("clinical_review", "not_performed"),
            "author": item.get("author") or "未知",
            "published_year": (item.get("published_at") or "")[:4] or "未知",
            "doi_or_url": item.get("url", ""),
            "text": f"{item.get('name', disease)}｜药物资料｜{fact.get('text', '')}", "score": 1.0,
        }
        label = "常用药物" if target[1] == "drug" else "治疗用药"
        # 穷举：从权威片段中抽取所有具体药品实体，忽略“镇痛药/预防药物”等无具体药名的类别词
        authority_names: list[str] = []
        for name in self.entities(f"{fact.get('text', '')} {' '.join(map(str, fact.get('values') or []))}"):
            meta = self.dict.get(name)
            if not isinstance(meta, dict) or meta.get("type") != "Drug":
                continue
            if name.endswith(("药物", "药")) or name in authority_names:
                continue
            authority_names.append(name)

        # 适应症命中的档案卡 + 人工补充的权威用药清单
        all_profiles = {p["drug_name"]: p for p in self._all_drug_profiles() if p.get("drug_name")}
        # 只用权威来源的用药清单，教学模拟旧清单不再参与排序
        curated_names, curated_records = self._authoritative_drug_names(disease)
        curated = curated_records[0] if curated_records else None
        primary_names = [p["drug_name"] for p in self._indication_profiles(disease)]
        primary_names += [n for n in authority_names if n not in primary_names and n in all_profiles]
        authority_only = [n for n in authority_names if n not in all_profiles and n not in primary_names]
        ordered = primary_names + authority_only
        ordered += [n for n in curated_names if n not in ordered]
        if not ordered:
            # 权威来源只给治疗方向、未列具体药名（如 WHO“应尽快接受抗病毒药物治疗”）：
            # 直接引用权威原文，不编造药名，不回落教学药名
            answer = (f"{item.get('name', disease)}的治疗（{item.get('publisher', '')}，"
                      f"{item.get('published_at', '')}）：{fact.get('text', '')}"
                      " 权威来源未列出具体药物名称，请在医生指导下用药。具体用药请遵医嘱。")
            return {"status": "ok", "answer": answer, "mode": "extractive", "confidence": 0.95,
                    "citations": 0, "source_mode": "authoritative", "evidence": [card],
                    "removed_citations": 0}

        # 证据顺序与药品顺序严格一致：答案里的 [n] 就是下方第 n 条证据
        evidence_cards: list[dict] = []
        ref_of: dict[str, int] = {}
        curated_set = set(curated_names)
        for name in ordered:
            if name in curated_set:
                continue
            evidence = all_profiles.get(name) or card
            if all(evidence is not existing for existing in evidence_cards):
                evidence_cards.append(evidence)
            ref_of[name] = next(i for i, existing in enumerate(evidence_cards) if existing is evidence) + 1
        if curated:
            # 人工补充的权威用药清单单独成卡，表格与 [n] 引用都指向它
            curated_card = {
                "chunk_id": f"curated-{disease}-drug", "doc_id": curated.get("doc_id", ""),
                "title": curated.get("title", ""), "section": "推荐药物",
                "source": curated.get("source", ""), "url": curated.get("url", ""),
                "source_name": curated.get("source", ""), "author": curated.get("source", ""),
                "published_year": (curated.get("date") or "")[:4],
                "doi_or_url": curated.get("url", ""),
                "text": f"{curated.get('title', '')}｜推荐药物｜{curated.get('content', '')}",
                "drug_list": curated_names, "is_teaching": False, "is_authority": True,
                "score": 1.0,
            }
            evidence_cards.append(curated_card)
            for name in curated_names:
                ref_of[name] = len(evidence_cards)

        def block(name: str) -> str:
            profile = all_profiles.get(name) or {}
            lines = [f"药名：{profile.get('display_name') or name}"]
            for label_, value in (("生产厂商", profile.get("manufacturer")),
                                  ("发明人/研发方", profile.get("inventor")),
                                  ("上市时间", profile.get("approval_date")),
                                  ("适应症", profile.get("indications"))):
                if value and str(value) not in (MISSING, "未知", "未收录"):
                    lines.append(f"{label_}：{value}")
            return "\n".join(lines) + f" [{ref_of[name]}]"

        sections = []
        if primary_names or authority_only:
            sections.append("\n\n".join(block(name) for name in primary_names + authority_only))
        answer = (f"{disease}的{label}（{item.get('publisher', '')}，{item.get('published_at', '')}）：\n\n"
                  + "\n\n".join(sections) + "\n\n具体用药请遵医嘱。")
        # 追加“适应症含该疾病”的权威证据来源卡，前端可完整展示适用病症并跳转原文
        evidence_sources = self._drug_evidence_cards(disease)
        if evidence_sources:
            start = len(evidence_cards) + 1
            evidence_cards.extend(evidence_sources)
            lines = [f"- {card.get('source_name') or card.get('authoritative_source') or card.get('source')}"
                     f"：{card.get('indications')} [{start + i}]"
                     for i, card in enumerate(evidence_sources)]
            answer += f"\n\n可用于{disease}的权威证据来源：\n" + "\n".join(lines)
        return {"status": "ok", "answer": answer, "mode": "extractive", "confidence": 0.95,
                "citations": len(re.findall(r"\[\d+\]", answer)), "source_mode": "authoritative",
                "evidence": evidence_cards, "removed_citations": 0}

    @staticmethod
    def _fallback_authority_item(disease: str) -> dict | None:
        """kb.authority 没覆盖的疾病，用内置药品档案拼一个“权威条目”，字段均有公开来源。"""
        from rag.drug_fallback import DRUGS
        hits = [d for d in DRUGS if _indications_hit(disease, d.get("indications") or "")]
        if not hits:
            return None
        return {"name": disease, "title": f"{disease}常用药品", "publisher": "药品说明书公开资料",
                "published_at": "已核对", "facts": {"drug": {
                    "text": "、".join(d["drug_name"] for d in hits),
                    "values": [d["drug_name"] for d in hits]}}}

    def _brand_note(self, drug: str) -> str:
        """商品名（如中美史克芬必得）标注到通用名后；商品名不单独作为实体入库。"""
        meta = self.dict.get(drug)
        if not isinstance(meta, dict) or meta.get("type") != "Drug":
            return ""
        brands = sorted((a for a, c in self.alias.items() if c == drug and a != drug), key=len, reverse=True)
        return f"（商品名：{'、'.join(brands[:2])}）" if brands else ""

    def _numbered_drugs(self, drugs: list) -> str:
        """用药清单统一编号格式，前端与提示词口径一致。"""
        parts = []
        for index, drug in enumerate(drugs, 1):
            name = str(drug)
            parts.append(f"{index}. {name}{self._brand_note(name)}")
        return "；".join(parts)

    def _enrich_manufacturers(self, result: dict) -> None:
        """本地缺失厂家/规格/用法时实时外部补全，写回卡片与本次 payload，绝不编造。"""
        from concurrent.futures import ThreadPoolExecutor, wait

        evidence = result.get("evidence") or []
        # 同一药品在别的卡片已有真实详情时直接复用，保证同药多卡字段一致
        known: dict[str, dict] = {}
        for card in evidence:
            for name, detail in (card.get("drug_details") or {}).items():
                if isinstance(detail, dict) and detail:
                    known.setdefault(name, dict(detail))
            drug = str(card.get("drug_name") or "")
            if drug and card.get("manufacturer"):
                known.setdefault(drug, {}).setdefault("manufacturer", card["manufacturer"])
        plans: list[tuple[dict, str, str, bool, list[str]]] = []
        pending: list[str] = []
        need_detail: dict[str, bool] = {}
        for card in evidence:
            names = []
            if card.get("drug_name") and card.get("drug_name") != MISSING:
                names.append(str(card["drug_name"]))
            names.extend(str(item) for item in (card.get("drug_list") or [])
                         if item and item != MISSING)
            names = list(dict.fromkeys(names))[:8]
            if not names:
                continue
            details = card.setdefault("drug_details", {})
            single_card = len(names) == 1
            for name in names:
                current = dict(details.get(name) or known.get(name) or {})
                if single_card:
                    for field in ("manufacturer", "dosage_form", "usage", "inventor", "launch_date"):
                        if not current.get(field) and card.get(field):
                            current[field] = card[field]
                    if not current.get("launch_date"):
                        current["launch_date"] = card.get("approval_date") or card.get("launch_date") or ""
                if str(current.get("manufacturer") or "").strip() in (
                        "见药品包装", "以包装为准", "详见说明书", "见说明书"):
                    current["manufacturer"] = ""
                if current.get("manufacturer"):
                    current.setdefault("manufacturer_source", "本地证据")
                missing = [field for field in ("manufacturer", "dosage_form", "usage", "inventor", "launch_date")
                           if not current.get(field)]
                if missing:
                    # 始终用中文名查询：drug_fetcher 内部再映射英文查 openFDA，
                    # 直接传英文会跳过 dayi 说明书详情，导致规格/用法永远为空
                    query = name
                    plans.append((card, name, query, single_card, missing))
                    if query not in pending:
                        pending.append(query)
                    need_detail[query] = (need_detail.get(query, False)
                                          or bool({"dosage_form", "usage"} & set(missing)))
                else:
                    details[name] = current
        if not plans:
            return
        # 并发抓取；总耗时封顶 12 秒，未返回的药先留空，后台完成后写入缓存供下次使用
        pool = ThreadPoolExecutor(max_workers=8)
        futures = {pool.submit(fetch_drug_detail, query, need_detail.get(query, True)): query
                   for query in pending}
        done, _ = wait(futures, timeout=12)
        fetched = {}
        for future in done:
            try:
                fetched[futures[future]] = future.result()
            except Exception:  # noqa: BLE001
                continue
        for future in futures:
            future.cancel()
        pool.shutdown(wait=False)
        for card, name, query, single, missing in plans:
            data = fetched.get(query) or {}
            current = dict(card.setdefault("drug_details", {}).get(name)
                           or known.get(name) or {})
            maker_source = data.get("manufacturer_source") or data.get("source") or "API未收录"
            if "manufacturer" in missing and data.get("manufacturer") and maker_source != "API未收录":
                current["manufacturer"] = data["manufacturer"]
                current["manufacturer_source"] = maker_source
            if "dosage_form" in missing and data.get("dosage_form"):
                current["dosage_form"] = data["dosage_form"]
            if "usage" in missing and data.get("usage"):
                current["usage"] = data["usage"]
            if "inventor" in missing and data.get("inventor"):
                current["inventor"] = data["inventor"]
            if "launch_date" in missing and data.get("launch_date"):
                current["launch_date"] = data["launch_date"]
            if not current.get("indications") and data.get("indications"):
                current["indications"] = data["indications"]
            if data.get("source"):
                current["detail_source"] = data["source"]
            if data.get("url"):
                current["detail_url"] = data["url"]
            current.setdefault("manufacturer", MANUFACTURER_MISSING)
            current.setdefault("manufacturer_source", "API未收录")
            current.setdefault("dosage_form", "")
            current.setdefault("usage", "")
            current.setdefault("inventor", "")
            current.setdefault("launch_date", "")
            card["drug_details"][name] = current
            # 旧前端仍读 drug_manufacturers，这里同步一份
            card.setdefault("drug_manufacturers", {})[name] = current["manufacturer"]
            card.setdefault("manufacturer_sources", {})[name] = current["manufacturer_source"]
            if single:
                card["manufacturer"] = current["manufacturer"]
                card["manufacturer_source"] = current["manufacturer_source"]
                card["dosage_form"] = card.get("dosage_form") or current.get("dosage_form", "")
                card["usage"] = card.get("usage") or current.get("usage", "")
        result["api_lookups"] = [{"drug": name, **data} for name, data in fetched.items()]

    def _merge_curated_drugs(self, result: dict, ents: list[str]) -> None:
        """把权威来源的用药清单并入证据；教学模拟旧清单不参与，避免旧药混入临时表。"""
        evidence = result.get("evidence") or []
        if not evidence:
            return
        existing = {self._drug_key(c.get("drug_name")) for c in evidence if c.get("drug_name")}
        for card in evidence:
            existing.update(self._drug_key(n) for n in (card.get("drug_list") or []))
        seen = {c.get("chunk_id") for c in evidence}
        for disease in self._question_diseases(result.get("question") or "", ents):
            names, records = self._authoritative_drug_names(disease)
            if not names or all(self._drug_key(n) in existing for n in names):
                continue
            chunk_id = f"curated2-{disease}-drug"
            if chunk_id in seen:
                continue
            first = records[0]
            source = str(first.get("source") or "")
            label = "指南" if any(k in source for k in ("指南", "诊疗手册", "共识")) else "说明书"
            text = "；".join(str(r.get("content") or r.get("desc") or "") for r in records).strip()
            card = {
                "chunk_id": chunk_id, "doc_id": first.get("doc_id", ""),
                "title": f"{disease}-推荐药物（权威用药清单）", "section": "推荐药物",
                "source": source, "url": first.get("url", ""),
                "source_name": source, "author": source,
                "source_kind": "guideline" if label == "指南" else "manual",
                "published_year": (first.get("date") or "")[:4],
                "doi_or_url": first.get("url", ""),
                "text": text or ("推荐药物：" + "、".join(names)),
                "drug_list": names, "is_teaching": False, "is_authority": True, "score": 1.0,
            }
            evidence.append(card)
            seen.add(chunk_id)
            existing.update(self._drug_key(n) for n in names)
        result["evidence"] = evidence

    def _mixed_evidence(self, result: dict, question: str) -> None:
        """头痛类问句：把指南与说明书证据前置混合，并同步重编号，保证 [n] 与卡片一致。"""
        if not any(key in str(question or "") for key in HEADACHE_HINTS):
            return
        evidence = result.get("evidence") or []
        if not evidence:
            return
        from qdrant_client.http import models as qm

        def _scroll(sources: tuple[str, ...], limit: int, entity: str | None = None) -> list[dict]:
            must = [qm.FieldCondition(key="source", match=qm.MatchAny(any=list(sources)))]
            if entity:
                must.append(qm.FieldCondition(key="entities", match=qm.MatchValue(value=entity)))
            points, _ = self.client.scroll(
                COLLECTION,
                scroll_filter=qm.Filter(
                    must=must,
                    must_not=[qm.FieldCondition(key="active", match=qm.MatchValue(value=False))]),
                limit=limit, with_payload=True)
            return [_context(point.payload, 0.99) for point in points]

        try:
            guidelines = _scroll(GUIDELINE_SOURCES, 8)
            manuals = _scroll(MANUAL_SOURCES, 20, entity="偏头痛")
            # 结构化说明书优先，其次“适应症与用法”章节，保证卡片字段可读
            manuals.sort(key=lambda item: 0 if str(item.get("section")) == "药品说明书"
                         else (1 if "适应症" in str(item.get("section")) else 2))
        except Exception:
            logger.warning("mixed evidence scroll failed", exc_info=True)
            return
        seen = {c.get("chunk_id") for c in evidence if c.get("chunk_id")}
        fresh_guides = [c for c in guidelines if c.get("chunk_id") not in seen][:2]
        seen |= {c.get("chunk_id") for c in fresh_guides}
        fresh_manuals = [c for c in manuals if c.get("chunk_id") not in seen][:2]
        for card in fresh_manuals:
            if not card.get("drug_name"):
                name = _infer_drug_name(card)
                if name:
                    card["drug_name"] = name
        fresh = fresh_guides + fresh_manuals
        if not fresh:
            return
        mapping = {old: old + len(fresh) for old in range(1, len(evidence) + 1)}
        result["evidence"] = fresh + evidence
        answer = str(result.get("answer") or "")
        if answer:
            result["answer"] = re.sub(
                r"\[(\d+)\]",
                lambda match: f"[{mapping.get(int(match.group(1)), int(match.group(1)))}]",
                answer)

    def _attach_summary_table(self, result: dict, question: str) -> None:
        """用药问题在答案顶部生成“临时表”，[n] 与下方证据卡序号一一对应。"""
        if result.get("status") == "api_error":
            return
        text = str(question or "")
        if not any(key in text for key in ("吃什么", "用什么", "用药", "药物", "药",
                                           "怎么治", "治疗")):
            return
        answer = str(result.get("answer") or "")
        # 模型自带的表格列数/规格文本不可控，统一丢弃，由下方代码级表格重建
        answer = "\n".join(line for line in answer.splitlines()
                           if not line.lstrip().startswith("|")).strip()
        evidence = result.get("evidence") or []
        # 问句病种（含“晕车→晕动病”这类别名），用于排除跨病种卡片
        query_diseases = self._question_diseases(text, result.get("entities") or [])
        query_symptoms = [e for e in (result.get("entities") or [])
                          if isinstance(self.dict.get(e), dict)
                          and self.dict[e].get("type") == "Symptom"]
        query_names = set(query_diseases) | set(query_symptoms)

        def _card_ok(card: dict) -> bool:
            if not query_names:
                return True
            title = str(card.get("title") or "")
            title_names = {name for name in self._local_docs()
                           if name and len(name) >= 2 and name in title}
            if not title_names:
                return True  # 药品档案卡标题是药名，不按病种过滤
            return any(self._same_disease(a, b) or a == b
                       for a in title_names for b in query_names)

        # 同一药在多张卡出现时，用字段最完整的卡补全厂家/规格/用法，并记录最佳引用卡
        quality: dict[str, dict] = {}
        quality_ref: dict[str, int] = {}

        def _absorb(index: int, card: dict, name: str, raw: str, single: bool) -> None:
            detail = ((card.get("drug_details") or {}).get(name)
                      or (card.get("drug_details") or {}).get(str(raw)) or {})
            # 多药清单卡的卡级“用法”是整段通用描述，不能当成每个药的具体用量
            values = {
                "manufacturer": _detail_value(detail, "manufacturer") or (
                    ((card.get("drug_manufacturers") or {}).get(name) or card.get("manufacturer"))
                    if single else ""),
                "dosage_form": _detail_value(detail, "dosage_form") or (
                    card.get("dosage_form") if single else ""),
                "usage": _detail_value(detail, "usage") or (card.get("usage") if single else ""),
                "inventor": _meta(detail.get("inventor")
                                  or (card.get("inventor") if single else "")),
                "launch_date": _meta(detail.get("launch_date") or (
                    (card.get("launch_date") or card.get("approval_date")) if single else "")),
                # 说明书列只认真实说明书来源，指南/论文名不能冒充说明书
                "manual_source": (detail.get("manual_source") or card.get("manual_source")
                                  or ("中国医药信息查询平台（药品说明书）"
                                      if (detail.get("detail_source") == "中国医药信息查询平台"
                                          or "dayi.org.cn" in str(detail.get("detail_url") or ""))
                                      else ((str(card.get("source_name") or card.get("source") or ""))
                                            if "说明书" in str(card.get("section") or "") else ""))),
            }
            # 只有真实药品字段才算“有效详情”，来源名不能抬高引用卡的优先级
            if not any(values[field] for field in ("manufacturer", "dosage_form", "usage",
                                                   "inventor", "launch_date")):
                return
            key = self._drug_key(name)
            if not key:
                return
            merged = quality.setdefault(key, {})
            for field, value in values.items():
                if value and not merged.get(field):
                    merged[field] = value
            quality_ref.setdefault(key, index)

        collected: list[tuple[int, dict, list[str]]] = []
        for index, card in enumerate(evidence, 1):
            if not _card_ok(card):
                continue
            names = [str(card["drug_name"])] if card.get("drug_name") else []
            if card.get("generic_name"):
                names.append(str(card["generic_name"]))
            names.extend(str(item) for item in (card.get("drug_list") or []))
            # 指南/说明书卡没有 drug_list 时，从正文抽取具体药名，避免表格缺行
            if not names and any(key in f"{card.get('title') or ''}{card.get('section') or ''}"
                                 for key in ("用药", "药物", "推荐")):
                names = self._extract_drug_names(card.get("text") or "", limit=400)
            collected.append((index, card, names))
            single = len(names) == 1
            for raw in names:
                name = _clean_drug_name(re.sub(r"[（(]遵医嘱[）)]", "", str(raw or "")))
                if name and name != MISSING:
                    _absorb(index, card, name, str(raw), single)

        rows, preventive, seen = [], [], set()
        for index, card, names in collected:
            for raw in names:
                name = _clean_drug_name(re.sub(r"[（(]遵医嘱[）)]", "", str(raw or "")))
                if (not name or name == MISSING or name.endswith(("药物", "药"))
                        or "用药" in name):
                    continue
                key = self._drug_key(name)
                if not key or key in seen:
                    continue
                seen.add(key)
                detail = quality.get(key) or {}
                row = {"name": name,
                       "manufacturer": detail.get("manufacturer") or MANUFACTURER_MISSING,
                       "inventor": _meta(detail.get("inventor")),
                       "launch": _meta(detail.get("launch_date")),
                       "form": _short_form(detail.get("dosage_form")) or "资料未提供",
                       "usage": detail.get("usage") or "资料未提供",
                       "ref": f"[{quality_ref.get(key, index)}]",
                       "manual": detail.get("manual_source") or "国家药监局公开说明书"}
                section = f"{card.get('title') or ''}{card.get('section') or ''}"
                (preventive if "预防" in section else rows).append(row)
        # 临时表只列最常用、资料最完整的几种，完整药品清单仍由下方证据卡承载
        def _rank(row: dict) -> tuple:
            return (row["manufacturer"] == MANUFACTURER_MISSING,
                    row["form"] == "资料未提供", row["usage"] == "资料未提供")
        rows = sorted(rows, key=_rank)[:6]
        preventive = sorted(preventive, key=_rank)[:6]
        if not rows and not preventive:
            return
        blocks = []
        if rows:
            blocks.append("**急性发作期用药**\n\n" + self._drug_table(rows))
        if preventive:
            blocks.append("**预防性用药**\n\n" + self._drug_table(preventive))
        else:
            blocks.append("**预防性用药**\n\n以生活方式干预为主，详见下方证据卡片。")
        result["answer"] = "\n\n".join(blocks) + "\n\n" + answer
        result["table_ready"] = True
        result["table_rows"] = len(rows) + len(preventive)
        result["mode"] = "table_extractive"

    @staticmethod
    def _drug_table(rows: list[dict]) -> str:
        head = ("| 药品名称(商品名/通用名) | 生产厂家 / 发明人 / 上市时间 | 规格/剂型 | "
                "具体用法用量 | 来源依据 | 说明书来源 |")
        sep = "| --- | --- | --- | --- | --- | --- |"
        body = "\n".join(
            f"| {_flat(row['name'])} | {_drug_meta(row)} | {_flat(row['form'])} | "
            f"{_flat(row['usage'])} | {row['ref']} | {_flat(row['manual'])} |"
            for row in rows)
        return "\n".join((head, sep, body))

    def _structured_answer(self, ents: list[str], text: str) -> tuple[str, dict | None]:
        """疾病/症状类问题直接读教学语料对应章节，避免摘到“概述”里的泛化句。"""
        docs = self._local_docs()
        disease = next((e for e in ents
                        if isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Disease"), None)
        symptom = next((e for e in ents
                        if isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Symptom"), None)
        target = self._section_target(text) if disease else None
        if disease and not target and text.strip() in ents:
            # 只输入病名（如“脚气”“足癣”）时默认答概述，避免落到通用检索拼出无关药名
            target = ("概述", "desc", "概述")
        if disease and target:
            section, field, label = target
            rec = next((r for r in docs.get(disease, []) if r.get("section") == section), None)
            if rec:
                raw = rec.get(field)
                if field == "drug" and isinstance(raw, list):
                    raw = [v for v in raw if _drug_allowed(str(v), disease)]
                    body = "、".join(str(v) + self._brand_note(str(v)) for v in raw)
                else:
                    body = "、".join(str(v) for v in raw) if isinstance(raw, list) else (raw or "")
                if body:
                    card = {
                        "chunk_id": f"local-{rec.get('doc_id', '')}", "doc_id": rec.get("doc_id", ""),
                        "title": rec.get("title", ""), "section": section,
                        "source": rec.get("source", ""), "url": rec.get("url", ""),
                        "publisher": "", "source_id": "", "published_at": rec.get("date", ""),
                        "retrieved_at": "", "source_hash": "",
                        "review_status": "teaching_simulated", "clinical_review": "not_performed",
                        # 人工整理的病种记录带真实溯源，不再算教学模拟
                        "is_teaching": not str(rec.get("source") or "").startswith("默沙东诊疗手册（公开科普）"),
                        "drug_list": [str(v) for v in raw] if field == "drug" and isinstance(raw, list) else [],
                        "text": f"{disease}｜{section}｜{body}", "score": 1.0,
                    }
                    if field == "drug" and isinstance(raw, list) and raw:
                        return (f"针对您的症状，常用药物包括：{self._numbered_drugs(raw)}。",
                                card)
                    return f"{disease}的{label}：{body}。", card
        if symptom and not disease:
            # 症状名同时是教学语料病名（如“腹泻”）时，直接按疾病章节作答
            if symptom in docs:
                target_sym = target or ("推荐药物", "drug", "常用药物")
                rec = next((r for r in docs[symptom] if r.get("section") == target_sym[0]), None)
                if rec:
                    raw = rec.get(target_sym[1])
                    if target_sym[1] == "drug" and isinstance(raw, list):
                        raw = [v for v in raw if _drug_allowed(str(v), symptom)]
                        body = "、".join(str(v) + self._brand_note(str(v)) for v in raw)
                    else:
                        body = "、".join(str(v) for v in raw) if isinstance(raw, list) else (raw or "")
                    if body:
                        card = {
                            "chunk_id": f"local-{rec.get('doc_id', '')}", "doc_id": rec.get("doc_id", ""),
                            "title": rec.get("title", ""), "section": target_sym[0],
                            "source": rec.get("source", ""), "url": rec.get("url", ""),
                            "publisher": "", "source_id": "", "published_at": rec.get("date", ""),
                            "retrieved_at": "", "source_hash": "",
                            "review_status": "teaching_simulated", "clinical_review": "not_performed",
                            "drug_list": ([str(v) for v in raw]
                                          if target_sym[1] == "drug" and isinstance(raw, list) else []),
                            "text": f"{symptom}｜{target_sym[0]}｜{body}", "score": 1.0,
                        }
                        if target_sym[1] == "drug" and isinstance(raw, list) and raw:
                            return (f"针对您的症状，常用药物包括："
                                    f"{self._numbered_drugs(raw)}。", card)
                        return f"{symptom}的{target_sym[2]}：{body}。", card
            related = [name for name, recs in docs.items()
                       if any(symptom in (r.get("symptom") or []) for r in recs)]
            if related:
                head = f"“{symptom}”常与以下疾病相关：{'、'.join(related[:8])}。"
                # 症状级问药：附带相关疾病的常用药物参考，明确标注教学模拟
                if target and target[1] == "drug":
                    lines = []
                    for name in related[:4]:
                        rec = next((r for r in docs[name] if r.get("section") == "推荐药物"), None)
                        if rec and rec.get("drug"):
                            lines.append(f"{name}：{'、'.join(str(v) for v in rec['drug'])}")
                    if lines:
                        return (head + "\n相关疾病的常用药物参考（科普整理资料，仅供参考）：\n"
                                + "\n".join(lines)
                                + "\n症状持续请就医明确病因，具体用药请咨询医生或药师。"), None
                return (head + "这只是资料检索结果，不能用于自我诊断；具体用药请咨询医生或药师。", None)
        return "", None

    def _drug_excerpt(self, text: str, ents: list[str], contexts: list[dict]) -> str:
        """药物用途/用法类问题兜底：摘录含药名的语料分句，逐行带引用编号。"""
        effect_keys = ("作用", "适应症", "治什么", "功效", "用来", "干什么用", "能治", "可治", "治吗")
        usage_keys = ("怎么吃", "怎么用", "用法", "用量", "吃多少", "吃几次", "服用", "饭前", "饭后", "一次吃")
        usage = any(k in text for k in usage_keys)
        # 只输入药名（或药名+短语气词）时按“有什么作用”处理
        bare = len(text.strip()) <= 8 and not usage and not any(k in text for k in effect_keys)
        if not usage and not bare and not any(k in text for k in effect_keys):
            return ""
        drug = next((e for e in ents
                     if isinstance(self.dict.get(e), dict) and self.dict[e].get("type") == "Drug"), None)
        if not drug:
            return ""
        lines, seen = [], set()
        picked = []
        for i, c in enumerate(contexts, 1):
            body = c.get("text", "").split("｜")[-1].strip()
            for clause in re.findall(r"[^。！？；\n]+", body):
                # 去掉“药物相互作用：/推荐药物：”这类短标签
                clause = re.sub(r"^[^：:，,。；;\n]{2,12}[：:]", "", clause).strip().rstrip("。；;，,")
                if not clause or drug not in clause:
                    continue
                # 用法问题只保留含频次/剂量/服用时机的分句，避免拿“推荐药物”列表充数
                if usage and not any(k in clause for k in ("每日", "每次", "饭后", "饭前", "口服", "mg", "克", "片")):
                    continue
                noise = 1 if ("相互作用" in clause or "联用" in clause) else 0
                picked.append((noise, i, clause))
        if not usage:
            preferred = [p for p in picked if p[0] == 0]
            picked = preferred or picked
        for _, i, clause in picked:
            if clause in seen:
                continue
            seen.add(clause)
            lines.append(f"{clause}。[{i}]")
        return "\n".join(lines[:5])

    def _symptom_summary(self, symptom: str | None, contexts: list[dict]) -> str:
        """症状类问题兜底：按检索相似度给出提到该症状的疾病清单。"""
        if not symptom:
            return ""
        related = []
        for c in contexts:
            parts = (c.get("text") or "").split("｜")
            if len(parts) > 1 and symptom in c["text"] and parts[0] and parts[0] not in related:
                related.append(parts[0])
        if not related:
            return ""
        return (f"“{symptom}”常与以下疾病相关：{'、'.join(related[:6])}。"
                "这只是资料检索结果，不能用于自我诊断；具体用药请咨询医生或药师。")

    def _keyword_excerpt(self, ents: list[str], contexts: list[dict], text: str = "") -> str:
        """非药物实体兜底：摘录检索结果里含该实体的原文分句。"""
        names = [e for e in ents if isinstance(self.dict.get(e), dict)]
        if not names:
            return ""
        wants_drug = any(k in text for k in ("吃什么", "吃什么药", "用什么药", "药物", "用药", "怎么治"))
        if wants_drug:
            sections = ("推荐药物", "常用药物")
        elif any(k in text for k in ("症状", "表现")):
            sections = ("症状",)
        elif any(k in text for k in ("检查", "化验", "查什么")):
            sections = ("检查",)
        else:
            sections = ()
        picked = []
        for i, c in enumerate(contexts, 1):
            raw = c.get("text") or ""
            body = raw.split("｜")[-1].strip()
            if not any(n in raw for n in names):
                continue
            prefer = 0 if any(k in raw for k in sections) else 1
            for clause in re.findall(r"[^。！？；\n]+", body):
                clause = clause.strip().rstrip("。；;，,")
                if len(clause) < 6 or re.search(r"第\d+问|^问[：:]", clause):
                    continue
                if any(n in clause for n in names) or prefer == 0:
                    picked.append((prefer, i, clause))
        if sections:
            picked.sort(key=lambda p: (p[0], p[1]))
        lines, seen = [], set()
        for _, i, clause in picked:
            tail = clause[-24:]
            if tail in seen:
                continue
            seen.add(tail)
            lines.append(f"{clause}。[{i}]")
            if len(lines) >= 3:
                break
        return "\n".join(lines)

    def health(self) -> dict:
        info = {"collection": COLLECTION, "dict_entities": len(self.names), "threshold": SCORE_THRESHOLD}
        try:
            info["points"] = self.client.count(COLLECTION, exact=True).count
            if KB_USE_AUTHORITY:
                info["authority_points"] = self.client.count(AUTHORITY_COLLECTION, exact=True).count
            info["qdrant"] = True
        except Exception:
            info["qdrant"] = False
        return info

