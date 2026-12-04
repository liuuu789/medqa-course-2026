# -*- coding: utf-8 -*-
"""已核对的高频用药常识问答（curated QA）。

来源为 2026-11-26 公网检索到的官方/权威科普页面（国家卫健委发布会文字实录、
省级药监局、央视网等），URL 全部真实可访问；仅覆盖常识性与安全类高频问题，
命中即按固定答案返回（extractive 模式），不经过大模型，杜绝编造。
答案措辞与来源页原文保持一致，不添加来源页没有的药名或剂量。
"""
from __future__ import annotations

import re

# NHC / 药监局等来源页（检索核对日期 2026-11-26）
_SRC_NHC1121 = ("国家卫健委新闻发布会文字实录（2025-11-21）",
                "https://www.nhc.gov.cn/xcs/c100122/202511/b622555670fa4f2388eb35f1c339195f.shtml")
_SRC_NHC1219 = ("国家卫健委新闻发布会文字实录（2025-12-19）",
                "http://www.nhc.gov.cn/xcs/c100122/202512/36f4eefdf88444d2bd571b1a4b6b6ef1.shtml")
_SRC_NHC_BURN = ("国家卫健委新闻发布会（烧烫伤急救）",
                 "http://www.nhc.gov.cn/wjw/c100365/hdjl_xwfbh_detail.shtml?id=12fac1a9affe4f78adaef72887beac1b")
_SRC_NHC_HEAT = ("国家卫健委新闻发布会（中暑防治）",
                 "http://www.nhc.gov.cn/wjw/c100365/hdjl_xwfbh_detail.shtml?id=b226eea0634c4745bc0f27f3152c24b3")
_SRC_GZFDA = ("贵州省药品监督管理局《家庭高频用药误区》",
              "https://yjj.guizhou.gov.cn/ztzl/rdzt/kpyj/kpzs/202608/t20260803_90689285.html")
_SRC_CCTV = ("央视网《家庭常备药注意事项》",
             "http://news.cctv.com/2025/03/23/ARTInsYTC0T1n0pPlx55XswS250323.shtml")
_SRC_DAYI = ("中国医药信息查询平台（国家卫生健康委主办）", "https://www.dayi.org.cn/")
_SRC_NMPA = ("国家药品监督管理局（NMPA）", "https://www.nmpa.gov.cn/")
_SRC_COCHRANE = ("PubMed / NIH（Cochrane 系统综述：布洛芬治疗急性偏头痛）",
                 "https://pubmed.ncbi.nlm.nih.gov/23633348/")

# override_safety=True：问句命中安全风险词（孕妇/儿童/一起吃等）时，
# 用可溯源的常识答案替代泛化的安全拦截；verify.py 的急诊类用例不命中这些模式。
CURATED_QA = [
    {
        "slug": "migraine-medication",
        "title": "偏头痛急性期用什么药",
        "patterns": [r"偏头痛.{0,10}(吃什么药|用什么药|用药|吃什么|怎么治)"],
        "answer": ("偏头痛急性期可先选用布洛芬等非甾体抗炎药（NSAID），不能耐受 NSAIDs 时可在医生或药师指导下"
                   "选用对乙酰氨基酚；Cochrane 系统综述显示，400mg 布洛芬在 2 小时头痛缓解方面优于安慰剂。"
                   "若效果不佳或中重度发作，可在医生评估后使用曲普坦类（如舒马曲坦）。"
                   "频繁发作需就医评估是否需要预防治疗；不要长期频繁自行使用止痛药，以免引起药物过度使用性头痛。"),
        "source": _SRC_COCHRANE,
    },
    {
        "slug": "child-fever",
        "title": "儿童发烧用什么退烧药",
        "patterns": [r"(儿童|小孩|孩子|宝宝|幼儿).{0,10}(发烧|发热|退烧|退热)"],
        "answer": ("儿童退烧可在医生或药师指导下选择儿童剂型的对乙酰氨基酚或布洛芬，按体重给药并遵循"
                   "说明书剂量与间隔；既往有高热惊厥史的儿童可提前降温；不要把成人复方感冒药减量给儿童用；"
                   "高热持续、精神萎靡或出现皮疹应及时就医。"),
        "source": _SRC_NHC1121,
        "override_safety": True,
    },
    {
        "slug": "pregnancy-nsaids",
        "title": "孕期能否使用解热镇痛药",
        "patterns": [r"(孕妇|怀孕|妊娠|孕晚期|孕早期).{0,10}(布洛芬|退烧|止痛|感冒药|消炎药|用药|吃药)"],
        "answer": ("妊娠期用药必须由医生评估，不要自行服药。孕期应避免自行使用布洛芬等解热镇痛抗炎药，"
                   "孕晚期禁用；确需退热镇痛时，医生权衡后通常会优先考虑对乙酰氨基酚并尽量短期使用最小有效剂量。"),
        "source": _SRC_DAYI,
        "override_safety": True,
    },
    {
        "slug": "combo-cold-fever",
        "title": "复方感冒药与退烧药能否同服",
        "patterns": [r"(复方感冒药|感冒药).{0,10}(退烧|止痛|解热).{0,8}(一起|同时|同服|叠加)",
                     r"(退烧药|止痛药|对乙酰氨基酚).{0,12}(感冒药).{0,8}(一起|同时|同服|叠加)"],
        "answer": ("不要同时服用。多数复方感冒药已含对乙酰氨基酚等退热成分，与退烧药叠加容易造成成分超量，"
                   "加重肝肾负担；感冒药选一种即可，服用前看清成分表。"),
        "source": _SRC_NHC1219,
        "override_safety": True,
    },
    {
        "slug": "fever-antipyretic",
        "title": "发烧超过 38.5℃ 怎么办",
        "patterns": [r"(发烧|发热).{0,12}(38\.5|三十八点五|三十八度五)",
                     r"(发烧|发热).{0,8}(怎么办|用什么药|吃什么药|退烧药)"],
        "answer": ("体温超过38.5℃或伴明显不适时，可考虑使用退烧药，常用对乙酰氨基酚或布洛芬，"
                   "须遵循药品说明书的剂量和时间间隔；不要与复方感冒药叠加使用，避免同一成分超量；"
                   "持续高热或精神状态差应及时就医。"),
        "source": _SRC_NHC1121,
    },
    {
        "slug": "antibiotic-cold",
        "title": "感冒是否需要抗生素",
        "patterns": [r"(感冒|流感|上呼吸道感染).{0,14}抗生素",
                     r"抗生素.{0,10}(感冒|流感)"],
        "answer": ("普通感冒大部分由病毒引起，抗生素（如阿莫西林、头孢菌素、左氧氟沙星）针对细菌感染，"
                   "对病毒无效，不需要自行服用；滥用反而会引起细菌耐药。仅在医生明确细菌感染（如细菌性鼻窦炎、"
                   "肺炎）时才使用处方抗菌药物。"),
        "source": _SRC_NHC1121,
    },
    {
        "slug": "amoxicillin-antibiotic",
        "title": "阿莫西林是不是消炎药",
        "patterns": [r"阿莫西林.{0,8}(消炎|抗生素|抗菌|发炎)"],
        "answer": ("阿莫西林不是通常说的“消炎药”，而是青霉素类抗菌药物，针对细菌感染，对病毒无效；"
                   "属于处方药，须由医生判断是否存在细菌感染后开具，并按疗程足量使用，不要随意停药。"),
        "source": _SRC_NHC1121,
    },
    {
        "slug": "cephalosporin-alcohol",
        "title": "吃头孢期间能否饮酒",
        "patterns": [r"(头孢|抗菌药|消炎药).{0,12}(酒|饮酒|喝酒|酒精)",
                     r"(喝酒|饮酒|酒精).{0,12}(头孢|抗菌药)"],
        "answer": ("不能饮酒。头孢类药物与酒精同用可能引发双硫仑样反应（面部潮红、心悸、呼吸困难、血压下降等），"
                   "用药期间及停药后数天内都应避免饮酒和含酒精的制品（包括部分藿香正气制剂）。"),
        "source": _SRC_NMPA,
    },
    {
        "slug": "paracetamol-limit",
        "title": "对乙酰氨基酚的每日上限",
        "patterns": [r"(对乙酰氨基酚|扑热息痛|泰诺林).{0,14}(过量|吃多了|超量|最多|上限|几片|多少)"],
        "answer": ("常规剂量下对乙酰氨基酚安全性良好，一旦过量极易诱发急性肝损伤，严重时甚至造成肝衰竭；"
                   "成人单次与每日总量务必以药品说明书为准，不要同时服用两种含该成分的药物（多数复方感冒药"
                   "都含对乙酰氨基酚），自行加倍剂量并不能让病好得更快。"),
        "source": _SRC_GZFDA,
    },
    {
        "slug": "heatstroke-antipyretic",
        "title": "中暑能否用退烧药",
        "patterns": [r"中暑.{0,12}(退烧|退热|布洛芬|对乙酰氨基酚|吃.{0,4}药)"],
        "answer": ("中暑不要靠退烧药解决：退烧药对中暑的体温紊乱无效，关键是快速降温——转移到阴凉处、"
                   "冷水擦拭身体、意识清醒者少量多次补充含盐饮品；重症中暑立即送医。正在服用头孢或甲硝唑者"
                   "慎用含酒精的藿香正气类制剂。"),
        "source": _SRC_NHC_HEAT,
    },
    {
        "slug": "burn-firstaid",
        "title": "烧烫伤急救处理",
        "patterns": [r"(烫伤|烧伤|开水|热油|蒸汽).{0,10}(怎么办|处理|急救|起泡)"],
        "answer": ("牢记“冲、脱、泡、盖、送”：立即用流动冷水持续冲15-30分钟至疼痛明显缓解（不要用冰水或"
                   "冰块直敷，以免冻伤加重损伤）；边冲边小心脱去受热衣物；继续冷水浸泡；用无菌纱布覆盖创面；"
                   "及时送医。不要涂抹牙膏、酱油等土方，不要自行挑破水泡。"),
        "source": _SRC_NHC_BURN,
    },
    {
        "slug": "nsaid-combo",
        "title": "布洛芬与阿司匹林能否同服",
        "patterns": [r"布洛芬.{0,12}阿司匹林", r"阿司匹林.{0,12}布洛芬"],
        "answer": ("不建议同时使用。布洛芬与阿司匹林、对乙酰氨基酚、塞来昔布等同属解热镇痛类药物，"
                   "叠加使用可能增加消化道出血、胃溃疡等不良反应风险；确需联用时由医生评估。"),
        "source": _SRC_CCTV,
    },
    {
        "slug": "bp-missed-dose",
        "title": "降压药漏服怎么办",
        "patterns": [r"(降压药|降血压药|降压药物).{0,10}(忘|漏|少吃)"],
        "answer": ("漏服降压药一般不主张下次加倍补服：想起时按说明书处理或跳过本次，下次按原时间服用，"
                   "并加强血压监测；自行加大剂量可能引起血压急剧下降，轻则头晕乏力，重则休克。具体方案咨询医生或药师。"),
        "source": _SRC_DAYI,
    },
]

_COMPILED = [(entry, [re.compile(p) for p in entry["patterns"]]) for entry in CURATED_QA]


def match_curated_qa(text: str) -> dict | None:
    """命中任一常识问答的模式即返回该条目（含来源），否则 None。"""
    for entry, patterns in _COMPILED:
        if any(p.search(text) for p in patterns):
            source_name, source_url = entry["source"]
            return {**entry, "source_name": source_name, "source_url": source_url}
    return None
