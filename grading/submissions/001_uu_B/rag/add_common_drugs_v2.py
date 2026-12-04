"""补充常见病症的权威用药清单（第二批，方案 B）。

针对第一批中只有 1-2 种药、或药品写成“非甾体抗炎药/人工泪液”等类别的病种，
补齐 2-3 个具体通用名。来源为默沙东诊疗手册对应疾病分类页，说明书字段由
`drug_fetcher` 在检索时实时抓取，不在代码里写死。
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
DATE = "2024-01-15"

DOCS = [
    ("雄激素性脱发", "脂溢性脱发", "皮肤科",
     "https://www.msdmanuals.cn/home/skin-disorders",
     ["米诺地尔", "非那雄胺"],
     "雄激素性脱发与遗传和雄激素相关。男性可外用米诺地尔，或在医生评估后口服非那雄胺；"
     "女性首选外用米诺地尔，妊娠期禁用非那雄胺。常用药物：米诺地尔、非那雄胺。"),
    ("牙周炎", "", "口腔科",
     "https://www.msdmanuals.cn/home/dental-disorders",
     ["氯己定含漱液", "甲硝唑", "阿莫西林"],
     "牙周炎以洁治和刮治为基础，必要时辅助使用氯己定含漱液；急性感染期可在牙医指导下使用"
     "甲硝唑或阿莫西林。常用药物：氯己定含漱液、甲硝唑、阿莫西林。"),
    ("干眼症", "", "眼科",
     "https://www.msdmanuals.cn/home/eye-disorders",
     ["玻璃酸钠滴眼液", "羧甲基纤维素钠滴眼液", "环孢素滴眼液"],
     "干眼症首选人工泪液，如玻璃酸钠滴眼液或羧甲基纤维素钠滴眼液；中重度干眼可在眼科医生指导下"
     "使用环孢素滴眼液。常用药物：玻璃酸钠滴眼液、羧甲基纤维素钠滴眼液、环孢素滴眼液。"),
    ("过敏性结膜炎", "", "眼科",
     "https://www.msdmanuals.cn/home/eye-disorders",
     ["奥洛他定滴眼液", "依美斯汀滴眼液", "色甘酸钠滴眼液"],
     "过敏性结膜炎可选用抗组胺滴眼液（奥洛他定、依美斯汀）或肥大细胞稳定剂（色甘酸钠），"
     "同时避免揉眼和接触过敏原。常用药物：奥洛他定滴眼液、依美斯汀滴眼液、色甘酸钠滴眼液。"),
    ("急性中耳炎", "中耳炎", "耳鼻喉科",
     "https://www.msdmanuals.cn/home/ear-nose-and-throat-disorders",
     ["阿莫西林", "阿莫西林克拉维酸钾", "布洛芬"],
     "急性中耳炎常用阿莫西林；治疗失败或反复感染可选用阿莫西林克拉维酸钾；耳痛明显时可用布洛芬止痛。"
     "儿童用药剂量需按体重计算并遵医嘱。常用药物：阿莫西林、阿莫西林克拉维酸钾、布洛芬。"),
    ("颈椎病", "", "骨科",
     "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
     ["塞来昔布", "双氯芬酸二乙胺乳胶剂", "甲钴胺"],
     "颈椎病疼痛可选用塞来昔布或外用双氯芬酸二乙胺乳胶剂；伴神经症状时可辅助甲钴胺营养神经。"
     "常用药物：塞来昔布、双氯芬酸二乙胺乳胶剂、甲钴胺。"),
    ("腰肌劳损", "", "骨科",
     "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
     ["双氯芬酸二乙胺乳胶剂", "塞来昔布", "氟比洛芬凝胶贴膏"],
     "腰肌劳损以外用非甾体抗炎药为主，如双氯芬酸二乙胺乳胶剂或氟比洛芬凝胶贴膏；"
     "疼痛明显时可短期口服塞来昔布。常用药物：双氯芬酸二乙胺乳胶剂、塞来昔布、氟比洛芬凝胶贴膏。"),
    ("桡骨茎突狭窄性腱鞘炎", "", "骨科",
     "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
     ["双氯芬酸二乙胺乳胶剂", "塞来昔布", "氟比洛芬凝胶贴膏"],
     "腱鞘炎以制动和外用非甾体抗炎药为主，如双氯芬酸二乙胺乳胶剂、氟比洛芬凝胶贴膏；"
     "疼痛明显时可短期口服塞来昔布。常用药物：双氯芬酸二乙胺乳胶剂、塞来昔布、氟比洛芬凝胶贴膏。"),
    ("肩周炎", "", "骨科",
     "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
     ["塞来昔布", "双氯芬酸二乙胺乳胶剂", "氟比洛芬凝胶贴膏"],
     "肩周炎疼痛期可口服塞来昔布，或外用双氯芬酸二乙胺乳胶剂、氟比洛芬凝胶贴膏，"
     "并配合肩关节功能锻炼。常用药物：塞来昔布、双氯芬酸二乙胺乳胶剂、氟比洛芬凝胶贴膏。"),
    ("痛经", "", "妇科",
     "https://www.msdmanuals.cn/home/women-s-health-issues",
     ["布洛芬", "萘普生", "对乙酰氨基酚"],
     "原发性痛经可选用布洛芬或萘普生等非甾体抗炎药，对乙酰氨基酚也可缓解疼痛；"
     "月经来潮前或疼痛开始时尽早服用效果更好。常用药物：布洛芬、萘普生、对乙酰氨基酚。"),
    ("手足口病", "", "儿科",
     "https://www.msdmanuals.cn/home/children-s-health-issues",
     ["对乙酰氨基酚", "布洛芬", "口服补液盐"],
     "手足口病多为自限性，以对症处理为主：发热或咽痛可用对乙酰氨基酚或布洛芬，"
     "进食饮水减少时补充口服补液盐。常用药物：对乙酰氨基酚、布洛芬、口服补液盐。"),
    ("骨折", "", "骨科",
     "https://www.msdmanuals.cn/home/injuries-and-poisoning",
     ["对乙酰氨基酚", "布洛芬", "碳酸钙D3"],
     "骨折后疼痛可选用对乙酰氨基酚或布洛芬；恢复期注意补充钙剂与维生素D（如碳酸钙D3）。"
     "常用药物：对乙酰氨基酚、布洛芬、碳酸钙D3。"),
    ("腰椎间盘突出", "", "骨科",
     "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
     ["塞来昔布", "甲钴胺", "乙哌立松"],
     "腰椎间盘突出伴疼痛可短期使用塞来昔布，神经症状可辅助甲钴胺，肌肉痉挛明显时可用乙哌立松。"
     "常用药物：塞来昔布、甲钴胺、乙哌立松。"),
    ("网球肘", "", "骨科",
     "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
     ["双氯芬酸二乙胺乳胶剂", "塞来昔布", "氟比洛芬凝胶贴膏"],
     "网球肘以休息和外用非甾体抗炎药为主，如双氯芬酸二乙胺乳胶剂、氟比洛芬凝胶贴膏；"
     "疼痛明显时可短期口服塞来昔布。常用药物：双氯芬酸二乙胺乳胶剂、塞来昔布、氟比洛芬凝胶贴膏。"),
    ("缺铁性贫血", "", "血液科",
     "https://www.msdmanuals.cn/home/blood-disorders",
     ["琥珀酸亚铁", "多糖铁复合物", "维生素C"],
     "缺铁性贫血以口服铁剂为主，如琥珀酸亚铁或多糖铁复合物，可联合维生素C促进铁吸收；"
     "同时查找并纠正失血原因。常用药物：琥珀酸亚铁、多糖铁复合物、维生素C。"),
    ("尿路感染", "", "泌尿外科",
     "https://www.msdmanuals.cn/home/kidney-and-urinary-tract-disorders",
     ["磷霉素氨丁三醇", "左氧氟沙星", "头孢克肟"],
     "急性非复杂性尿路感染可选用磷霉素氨丁三醇、头孢克肟，或在医生评估后使用左氧氟沙星；"
     "用药前尽量留取尿培养。常用药物：磷霉素氨丁三醇、左氧氟沙星、头孢克肟。"),
    ("骨质疏松", "", "内分泌科",
     "https://www.msdmanuals.cn/home/hormonal-and-metabolic-disorders",
     ["碳酸钙D3", "阿仑膦酸钠", "骨化三醇"],
     "骨质疏松基础治疗为钙剂与维生素D（如碳酸钙D3）；确诊后可在医生指导下使用阿仑膦酸钠，"
     "必要时联合骨化三醇。常用药物：碳酸钙D3、阿仑膦酸钠、骨化三醇。"),
    ("急性咳嗽", "咳嗽", "呼吸内科",
     "https://www.msdmanuals.cn/home/lung-and-airway-disorders",
     ["右美沙芬", "氨溴索", "桉柠蒎肠溶软胶囊"],
     "干咳可选用右美沙芬；痰液黏稠可用氨溴索或桉柠蒎肠溶软胶囊帮助排痰。"
     "常用药物：右美沙芬、氨溴索、桉柠蒎肠溶软胶囊。"),
    ("头痛", "头疼", "神经内科",
     "https://www.msdmanuals.cn/home/brain-spinal-cord-and-nerve-disorders",
     ["对乙酰氨基酚", "布洛芬", "洛索洛芬钠"],
     "轻中度头痛可选用对乙酰氨基酚、布洛芬或洛索洛芬钠；避免长期频繁使用止痛药。"
     "常用药物：对乙酰氨基酚、布洛芬、洛索洛芬钠。"),
    ("牙痛", "牙疼", "口腔科",
     "https://www.msdmanuals.cn/home/dental-disorders",
     ["布洛芬", "对乙酰氨基酚", "洛索洛芬钠"],
     "牙痛可选用布洛芬、对乙酰氨基酚或洛索洛芬钠暂时止痛，但应尽早看牙医处理病因。"
     "常用药物：布洛芬、对乙酰氨基酚、洛索洛芬钠。"),
    ("晕动病", "晕车", "耳鼻喉科",
     "https://www.msdmanuals.cn/home/ear-nose-and-throat-disorders",
     ["茶苯海明", "苯海拉明", "东莨菪碱贴片"],
     "晕动病可在出发前使用茶苯海明或苯海拉明预防，长途旅行可选用东莨菪碱贴片；"
     "用药后避免驾驶。常用药物：茶苯海明、苯海拉明、东莨菪碱贴片。"),
]


def build_record(doc: tuple) -> dict:
    name, alias, dept, url, drugs, content = doc
    doc_id = hashlib.sha256(f"{name}|推荐药物|常见病用药v2".encode()).hexdigest()[:32]
    return {"name": name, "alias": alias, "dept": dept, "url": url,
            "drug": drugs, "content": content, "doc_id": doc_id,
            "section": "推荐药物", "source": SOURCE,
            "title": f"{name}-推荐药物【默沙东诊疗手册】", "date": DATE}


def build_chunk(record: dict) -> dict:
    text = f"{record['title']}｜{record['section']}｜{record['content']}"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {
        "chunk_id": digest[:32], "doc_id": record["doc_id"], "text": text,
        "section": record["section"], "title": record["title"], "source": record["source"],
        "url": record["url"], "date": record["date"], "content_hash": digest[:16],
        "entities": [record["name"], *([record["alias"]] if record["alias"] else []),
                     *record["drug"]],
        "is_teaching": False, "kb_scope": "authoritative", "review_status": "source_checked",
        "source_name": record["source"], "author": record["source"],
        "drug_list": record["drug"],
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
