"""真实公网链接映射：替换教学语料的假域名，保证「查看原文」不会出现 DNS 死链。

映射优先级：
1. 药品：说明书 / 循证页面（丁香园、中国医药信息查询平台、PubMed）；
2. 疾病：默沙东诊疗手册对应科室章节；
3. 其余：四个权威站点主页，均为公网真实地址（已人工校验可访问）。
"""
from __future__ import annotations

from urllib.parse import urlparse

MSD = "https://www.msdmanuals.cn"
DXY = "https://drugs.dxy.cn/"
DAYI = "https://m.dayi.org.cn/"
PUBMED = "https://pubmed.ncbi.nlm.nih.gov/"

# 默沙东诊疗手册科室章节（已校验：200 或 308 正常跳转）
DEPARTMENT_PAGES = {
    "呼吸内科": f"{MSD}/home/lung-and-airway-disorders",
    "心血管内科": f"{MSD}/home/heart-and-blood-vessel-disorders",
    "消化内科": f"{MSD}/home/digestive-disorders",
    "内分泌科": f"{MSD}/home/hormonal-and-metabolic-disorders",
    "神经内科": f"{MSD}/home/brain-spinal-cord-and-nerve-disorders",
    "肾内科": f"{MSD}/home/kidney-and-urinary-tract-disorders",
    # 以下两个科室章节地址校验为 404，统一回落到手册主页
    "骨科风湿科": f"{MSD}/",
    "感染科": f"{MSD}/",
    "皮肤科": f"{MSD}/home/skin-disorders",
    "儿科": f"{MSD}/home/children-s-health-issues",
    "妇科": f"{MSD}/home/women-s-health-issues",
    "眼科耳鼻喉": f"{MSD}/home/eye-disorders",
    "口腔科": f"{MSD}/home/mouth-and-dental-disorders",
    "精神心理科": f"{MSD}/home/mental-health-disorders",
}

# 药品专属页面：布洛芬用中国医药信息查询平台说明书页，芬必得用丁香园药品页
DRUG_PAGES = {
    # 丁香园旧版 baidu/aspirin 页用 http 加载 CSS，https 下被浏览器拦截变成无样式；
    # 新版 /pc/drug/<id> 未登录会命中登录墙，这里改用公开可访问的站内搜索结果页
    "芬必得": f"{DXY}pc/search?keyword=%E8%8A%AC%E5%BF%85%E5%BE%97",
    # 详情页 drugId 会随平台改版失效，统一走站内搜索，保证点开就是相关药品结果
    "布洛芬": f"{DAYI}search?keyword=%E5%B8%83%E6%B4%9B%E8%8A%AC",
    "对乙酰氨基酚": f"{PUBMED}?term=acetaminophen",
    "阿司匹林": f"{PUBMED}?term=aspirin",
    "舒马曲坦": f"{PUBMED}?term=sumatriptan",
}

# 疾病专属页面：偏头痛绑定 Cochrane 系统综述与默沙东章节
DISEASE_PAGES = {
    "偏头痛": [
        f"{PUBMED}23633348/",
        f"{MSD}/home/brain-spinal-cord-and-nerve-disorders/headaches/migraines",
    ],
}

SITE_NAMES = {
    "drugs.dxy.cn": "丁香园用药助手",
    "m.dayi.org.cn": "中国医药信息查询平台",
    "www.msdmanuals.cn": "默沙东诊疗手册",
    "pubmed.ncbi.nlm.nih.gov": "PubMed / NIH",
}

# 教学语料轮流落到的权威主页，保证同一疾病也有多站点来源
AUTHORITY_HOMES = (f"{MSD}/", DXY, DAYI, PUBMED)


def department_page(dept: str) -> str:
    """科室章节页；未知科室回落默沙东主页。"""
    return DEPARTMENT_PAGES.get(dept, f"{MSD}/")


def drug_page(drug: str) -> str:
    """药品专属页；未收录时返回空串，由调用方回落到权威主页。"""
    for key, url in DRUG_PAGES.items():
        if key and key in (drug or ""):
            return url
    return ""


def real_url(dept: str = "", disease: str = "", section: str = "", variant: int = 0,
             drug: str = "") -> str:
    """按「药品 > 疾病 > 科室 > 权威主页」优先级给出真实可访问的 URL。"""
    page = drug_page(drug)
    if page:
        return page
    pages = DISEASE_PAGES.get(disease or "")
    if pages:
        return pages[variant % len(pages)]
    homes = (department_page(dept), DXY, DAYI, PUBMED)
    return homes[variant % len(homes)]


def site_name(url: str) -> str:
    """URL → 站点中文名，供证据卡展示。"""
    host = urlparse(url or "").netloc.lower()
    return SITE_NAMES.get(host, "权威资料")


def is_fake(url: str) -> bool:
    """历史假域名判定，用于批量修复存量数据。"""
    return "corpus.med.local" in str(url or "")
