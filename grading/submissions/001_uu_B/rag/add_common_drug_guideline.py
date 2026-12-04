"""补充常见病症的权威用药清单（方案 B）。

每个病种一条“推荐药物”语料，来源为默沙东诊疗手册大众版对应疾病分类页（真实公开页面）；
药品只列常用通用名，规格/用法/厂家由检索期 `drug_fetcher` 从中国医药信息查询平台与
openFDA 动态补全，不在代码里写死。
用法（容器内 /app）：
    python rag/add_common_drug_guideline.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from ingest import index_chunks  # noqa: E402
from rag.add_common_diseases import append_clean, append_raw  # noqa: E402

SOURCE = "默沙东诊疗手册大众版·常见病用药"
DATE = "2024-01-01"

DOCS = [
    {
        "name": "腹泻", "alias": "拉肚子", "dept": "消化内科", "symptom": ["大便次数增多", "稀水样便", "腹痛", "脱水"],
        "url": "https://www.msdmanuals.cn/home/digestive-disorders",
        "drug": ["口服补液盐", "蒙脱石散", "益生菌制剂"],
        "prevent": ["注意饮食卫生", "饭前便后洗手", "腹泻期间补充水分和电解质", "血便或高热及时就医"],
        "content": "腹泻以补液和电解质补充为基础。轻中度腹泻可选用口服补液盐；蒙脱石散可吸附毒素、保护肠黏膜；"
                   "益生菌制剂有助于恢复肠道菌群。不建议常规使用洛哌丁胺等止泻药，尤其伴发热或血便时。"
                   "常用药物：口服补液盐、蒙脱石散、益生菌制剂。",
    },
    {
        "name": "普通感冒", "alias": "感冒", "dept": "呼吸内科", "symptom": ["鼻塞", "流涕", "打喷嚏", "咽痛", "低热"],
        "url": "https://www.msdmanuals.cn/home/infections",
        "drug": ["对乙酰氨基酚", "布洛芬", "氯雷他定"],
        "prevent": ["勤洗手", "保持室内通风", "感冒高发期少去人群密集场所"],
        "content": "普通感冒多为病毒感染，病程自限。发热、咽痛或全身酸痛时可选用对乙酰氨基酚或布洛芬；"
                   "喷嚏、流涕明显时可选用氯雷他定。普通感冒不需要常规使用抗生素。"
                   "常用药物：对乙酰氨基酚、布洛芬、氯雷他定。",
    },
    {
        "name": "发热", "alias": "发烧", "dept": "急诊科", "symptom": ["体温升高", "畏寒", "乏力", "肌肉酸痛"],
        "url": "https://www.msdmanuals.cn/home/infections",
        "drug": ["对乙酰氨基酚", "布洛芬"],
        "prevent": ["多饮水", "注意休息", "监测体温", "持续高热及时就医"],
        "content": "发热以对因治疗为主，体温升高明显或不适时可选用对乙酰氨基酚或布洛芬，"
                   "两次用药间隔至少4-6小时，24小时不超过4次；不要同时叠加多种含相同成分的复方感冒药。"
                   "常用药物：对乙酰氨基酚、布洛芬。",
    },
    {
        "name": "急性咳嗽", "alias": "咳嗽", "dept": "呼吸内科", "symptom": ["干咳", "咳痰", "咽痒", "胸闷"],
        "url": "https://www.msdmanuals.cn/home/lung-and-airway-disorders",
        "drug": ["右美沙芬", "氨溴索"],
        "prevent": ["戒烟", "避免冷空气刺激", "保持室内湿度", "咳嗽超过3周或咯血及时就医"],
        "content": "急性咳嗽以对因处理为主。干咳影响休息时可选用右美沙芬；痰液黏稠不易咳出时可选用氨溴索化痰。"
                   "常用药物：右美沙芬、氨溴索。",
    },
    {
        "name": "头痛", "alias": "头疼", "dept": "神经内科", "symptom": ["头部胀痛", "搏动性头痛", "紧箍感", "恶心"],
        "url": "https://www.msdmanuals.cn/home/brain-spinal-cord-and-nerve-disorders",
        "drug": ["对乙酰氨基酚", "布洛芬"],
        "prevent": ["规律作息", "避免过度劳累", "减少酒精和咖啡因", "突发剧烈头痛立即就医"],
        "content": "轻中度头痛可选用对乙酰氨基酚或布洛芬；每月使用止痛药不宜超过10天，避免药物过度使用性头痛。"
                   "突发剧烈头痛、伴发热呕吐或神经功能缺损时应立即就医。常用药物：对乙酰氨基酚、布洛芬。",
    },
    {
        "name": "牙痛", "alias": "牙疼", "dept": "口腔科", "symptom": ["牙痛", "冷热刺激痛", "夜间痛", "牙龈肿胀"],
        "url": "https://www.msdmanuals.cn/home/dental-disorders",
        "drug": ["布洛芬", "对乙酰氨基酚"],
        "prevent": ["早晚刷牙", "定期口腔检查", "避免过冷过热食物", "牙痛持续及时看牙医"],
        "content": "牙痛多由龋齿、牙髓炎或根尖周炎引起，止痛可选用布洛芬或对乙酰氨基酚，但止痛药不能替代牙科处理，"
                   "应尽早看牙医去除病因。常用药物：布洛芬、对乙酰氨基酚。",
    },
    {
        "name": "高血压", "alias": "血压高", "dept": "心内科", "symptom": ["头晕", "头痛", "心悸", "耳鸣"],
        "url": "https://www.msdmanuals.cn/home/cardiovascular-disorders",
        "drug": ["氨氯地平", "缬沙坦", "美托洛尔"],
        "prevent": ["限盐", "控制体重", "规律运动", "戒烟限酒", "家庭自测血压"],
        "content": "常用降压药包括钙通道阻滞剂（氨氯地平）、血管紧张素受体阻滞剂（缬沙坦）、β受体阻滞剂（美托洛尔），"
                   "需医生评估后长期规律服用，不可自行停药。常用药物：氨氯地平、缬沙坦、美托洛尔。",
    },
    {
        "name": "2型糖尿病", "alias": "糖尿病", "dept": "内分泌科", "symptom": ["多饮", "多尿", "多食", "体重下降"],
        "url": "https://www.msdmanuals.cn/home/hormonal-and-metabolic-disorders",
        "drug": ["二甲双胍", "西格列汀", "阿卡波糖"],
        "prevent": ["控制总热量", "规律运动", "监测血糖", "定期查糖化血红蛋白"],
        "content": "二甲双胍为2型糖尿病一线用药；单药控制不佳时可联合西格列汀或阿卡波糖。用药需遵医嘱并监测血糖。"
                   "常用药物：二甲双胍、西格列汀、阿卡波糖。",
    },
    {
        "name": "痛风", "alias": "高尿酸", "dept": "风湿免疫科", "symptom": ["关节红肿热痛", "第一跖趾关节痛", "夜间痛醒", "高尿酸"],
        "url": "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
        "drug": ["秋水仙碱", "依托考昔", "非布司他"],
        "prevent": ["限制高嘌呤食物", "戒酒", "多饮水", "控制体重", "避免剧烈运动诱发"],
        "content": "痛风急性期可选用秋水仙碱或非甾体抗炎药（如依托考昔）控制炎症；缓解期降尿酸可选用非布司他。"
                   "具体方案需遵医嘱。常用药物：秋水仙碱、依托考昔、非布司他。",
    },
    {
        "name": "晕动病", "alias": "晕车", "dept": "耳鼻喉科", "symptom": ["头晕", "恶心", "呕吐", "出冷汗"],
        "url": "https://www.msdmanuals.cn/home/ear-nose-and-throat-disorders",
        "drug": ["茶苯海明"],
        "prevent": ["乘车船前避免过饱", "选择前排座位", "保持通风", "出发前30-60分钟服药"],
        "content": "晕动病可在乘车、船、飞机前30-60分钟服用茶苯海明预防，服药后避免驾驶或操作机械。"
                   "常用药物：茶苯海明。",
    },
]


def build_record(doc: dict) -> dict:
    doc_id = hashlib.sha256(f"{doc['name']}|推荐药物|常见病用药".encode()).hexdigest()[:32]
    return {**doc, "doc_id": doc_id, "section": "推荐药物", "source": SOURCE,
            "title": f"{doc['name']}-推荐药物【默沙东诊疗手册】", "date": DATE}


def build_chunk(record: dict) -> dict:
    text = f"{record['title']}｜{record['section']}｜{record['content']}"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {
        "chunk_id": digest[:32], "doc_id": record["doc_id"], "text": text,
        "section": record["section"], "title": record["title"], "source": record["source"],
        "url": record["url"], "date": record["date"], "content_hash": digest[:16],
        "entities": [record["name"], record["alias"], *record["symptom"], *record["drug"]],
        "is_teaching": False, "kb_scope": "authoritative", "review_status": "source_checked",
        "source_name": record["source"], "author": record["source"], "drug_list": record["drug"],
    }


def main() -> int:
    records = [build_record(doc) for doc in DOCS]
    added = append_clean(records)
    raw_added = append_raw(records)
    stats: dict = {}
    index_chunks([build_chunk(record) for record in records], stats)
    print(json.dumps({"new_docs": added, "new_raw": raw_added, "chunks": len(records),
                      "stats": stats}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
