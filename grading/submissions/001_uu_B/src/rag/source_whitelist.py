"""日常病种 → 中国医药信息查询平台（dayi）疾病详情页白名单。

为什么需要白名单：站内搜索页（/search?keyword=）和专题页在演示时容易跳不到对应正文，
学员点开只看到搜索结果列表。这里只收录「标题与病名逐字一致」且实测 HTTP 200 的详情页，
前端点击即可直接打开该病的病因/症状/治疗/注意事项正文。

维护约定：
- 键必须是语料 title 里「病名-章节」的病名（划分前先 partition("-")）。
- 新增条目前必须人工核验 <title> 前缀等于病名；标题不一致的宁可不收，回落搜索页。
- 「脚气」不收录：dayi 的“脚气”词条是中医脚气病（维生素B1缺乏），不是足癣，
  口语脚气统一由语料规范名「足癣」命中本表。
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

# 中国疾控中心健康科普频道（2026-11-26 实测 200；旧 /jkzt/ 已 404）
CDC_TOPIC = "https://www.chinacdc.cn/jkkp/"
# 批量核验落库的病种详情页（标题与病名逐字一致、实测 200）
_PAGES_FILE = Path(__file__).resolve().parents[1] / "data" / "authority" / "disease_pages.json"
# dayi 没有独立词条的病名，用默沙东诊疗手册中文版的具体正文页补位
_OTHER_FILE = Path(__file__).resolve().parents[1] / "data" / "authority" / "other_pages.json"
try:
    _RESOLVED = json.loads(_PAGES_FILE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    _RESOLVED = {}
try:
    _OTHER = json.loads(_OTHER_FILE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    _OTHER = {}
# 常见药品通用名 → dayi 药品详情页（厂商信息仍来自已核对档案）
_DRUG_FILE = Path(__file__).resolve().parents[1] / "data" / "authority" / "drug_pages.json"
try:
    _DRUGS = json.loads(_DRUG_FILE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    _DRUGS = {}

DISEASE_DETAIL = {
    # 皮肤科
    "湿疹": "https://www.dayi.org.cn/disease/1150933",
    "特应性皮炎": "https://www.dayi.org.cn/disease/1158101",
    "荨麻疹": "https://www.dayi.org.cn/disease/1125078",
    "痤疮": "https://www.dayi.org.cn/disease/1125499",
    "足癣": "https://www.dayi.org.cn/disease/1149958",
    "甲真菌病": "https://www.dayi.org.cn/disease/1123455",
    "灰指甲": "https://www.dayi.org.cn/disease/1160403",
    "银屑病": "https://www.dayi.org.cn/disease/1144507",
    "牛皮癣": "https://www.dayi.org.cn/disease/1161687",
    "脂溢性脱发": "https://www.dayi.org.cn/disease/1155756",
    # 口腔 / 眼科 / 耳鼻喉
    "复发性口腔溃疡": "https://www.dayi.org.cn/disease/1161707",
    "口腔溃疡": "https://www.dayi.org.cn/disease/1151852",
    "牙周炎": "https://www.dayi.org.cn/disease/1155764",
    "干眼症": "https://www.dayi.org.cn/disease/1145166",
    "过敏性结膜炎": "https://www.dayi.org.cn/disease/1150285",
    "急性中耳炎": "https://www.dayi.org.cn/disease/1151558",
    "中耳炎": "https://www.dayi.org.cn/disease/1151577",
    "过敏性鼻炎": "https://www.dayi.org.cn/disease/1127067",
    "变应性鼻炎": "https://www.dayi.org.cn/disease/1119265",
    "鼻窦炎": "https://www.dayi.org.cn/disease/1151538",
    "慢性咽炎": "https://www.dayi.org.cn/disease/1123874",
    "咽炎": "https://www.dayi.org.cn/disease/1151579",
    # 骨关节 / 外科
    "颈椎病": "https://www.dayi.org.cn/disease/1124480",
    "神经根型颈椎病": "https://www.dayi.org.cn/disease/1129899",
    "腰肌劳损": "https://www.dayi.org.cn/disease/1123375",
    "桡骨茎突狭窄性腱鞘炎": "https://www.dayi.org.cn/disease/1157965",
    "腱鞘炎": "https://www.dayi.org.cn/disease/1151775",
    "肩周炎": "https://www.dayi.org.cn/disease/1132449",
    "骨折": "https://www.dayi.org.cn/disease/1122741",
    "踝关节扭伤": "https://www.dayi.org.cn/disease/1156821",
    "腰椎间盘突出": "https://www.dayi.org.cn/disease/1160518",
    "膝关节炎": "https://www.dayi.org.cn/disease/1157751",
    "网球肘": "https://www.dayi.org.cn/disease/1151823",
    "肱骨外上髁炎": "https://www.dayi.org.cn/disease/1151825",
    "骨质疏松": "https://www.dayi.org.cn/disease/1125962",
    "骨质疏松症": "https://www.dayi.org.cn/disease/1150540",
    # 妇科 / 儿科 / 急诊
    "痛经": "https://www.dayi.org.cn/disease/1151665",
    "原发性痛经": "https://www.dayi.org.cn/disease/1020011",
    "手足口病": "https://www.dayi.org.cn/disease/1010871",
    "中暑": "https://www.dayi.org.cn/disease/1030012",
    "烫伤": "https://www.dayi.org.cn/disease/1145162",
    # 消化 / 泌尿 / 血液
    "拉肚子": "https://www.dayi.org.cn/disease/1156316",
    "便秘": "https://www.dayi.org.cn/disease/1027022",
    "胃食管反流病": "https://www.dayi.org.cn/disease/1156608",
    "反流性食管炎": "https://www.dayi.org.cn/disease/1156383",
    "慢性胃炎": "https://www.dayi.org.cn/disease/1155772",
    "胃炎": "https://www.dayi.org.cn/disease/1151850",
    "缺铁性贫血": "https://www.dayi.org.cn/disease/1142213",
    "贫血": "https://www.dayi.org.cn/disease/1027012",
    "尿路感染": "https://www.dayi.org.cn/disease/1142180",
    # 慢病主力演示
    "高血压": "https://www.dayi.org.cn/disease/1150929",
    "糖尿病": "https://www.dayi.org.cn/disease/1145179",
    # 同义病名映射：dayi 页面用其中一种叫法，正文为同一疾病的病因/症状/治疗
    "烧烫伤": "https://www.dayi.org.cn/disease/1145162",   # dayi 词条名「烫伤」
    "腹泻": "https://www.dayi.org.cn/disease/1156316",     # dayi 词条名「拉肚子」
    "膝骨关节炎": "https://www.dayi.org.cn/disease/1157751",  # dayi 词条名「膝关节炎」
    "雄激素性脱发": "https://www.dayi.org.cn/disease/1155756",  # dayi 词条名「脂溢性脱发」
}


def disease_detail(disease: str) -> str:
    """白名单、批量核验表、其他权威站点任一命中时返回具体正文页。"""
    name = str(disease or "").strip()
    return DISEASE_DETAIL.get(name) or _RESOLVED.get(name, "") or _OTHER.get(name, "")


def drug_detail(name: str) -> str:
    """常见药品在 dayi 的说明书详情页，未收录返回空串。"""
    return _DRUGS.get(str(name or "").strip(), "")


def _source_label(url: str) -> str:
    if "msdmanuals.cn" in url:
        return "默沙东诊疗手册"
    if "dayi.org.cn" in url:
        return "中国医药信息查询平台"
    return "中国疾控中心"


def disease_sources(disease: str) -> list[dict]:
    """病种溯源链接：优先具体正文页，未收录才回落站内搜索页（均已实测可打开）。"""
    name = str(disease or "").strip()
    url = disease_detail(name) or f"https://m.dayi.org.cn/search?keyword={quote(name)}"
    return [
        {"name": _source_label(url), "url": url},
        {"name": "中国疾控中心", "url": CDC_TOPIC},
    ]
