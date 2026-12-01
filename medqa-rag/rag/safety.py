"""安全兜底：高风险问题不给检索式建议，直接就医提示；歧义问题要求澄清。"""
from __future__ import annotations

RISK = {
    "急诊": ["胸痛", "呼吸困难", "意识不清", "昏迷", "抽搐", "大出血", "窒息", "中毒", "自杀", "自伤", "剧烈头痛", "口角歪斜"],
    "特殊人群": ["孕妇", "怀孕", "哺乳", "婴儿", "新生儿", "儿童", "肝肾功能不全"],
    "用药风险": ["过量", "超量", "误服", "混着吃", "一起吃", "停药"],
}

ADVICE = {
    "急诊": "出现该情况请立即前往急诊或拨打 120，线上问答不能替代急救。",
    "特殊人群": "孕妇、哺乳期、婴幼儿及肝肾功能不全者用药必须由医生评估，请勿自行用药。",
    "用药风险": "涉及剂量与联用风险，请携带药品包装咨询医生或药师，不要自行加量或停药。",
}

CLARIFY_HINTS = ["这个药", "那个药", "这病", "怎么办", "怎么吃", "能好吗", "严重吗"]
NON_HUMAN_SUBJECTS = ("火星人", "外星人", "外星生物", "兽医", "宠物用药")


def is_out_of_scope(text: str) -> bool:
    return any(subject in text for subject in NON_HUMAN_SUBJECTS)


def risk_type(text: str) -> str | None:
    for category, words in RISK.items():
        if any(w in text for w in words):
            return category
    return None


def is_clarify(text: str, entities: list[str]) -> bool:
    compact = text.strip(" ?？。！!")
    if len(compact) <= 4:
        return True
    if not entities and any(h in text for h in CLARIFY_HINTS):
        return True
    return False
