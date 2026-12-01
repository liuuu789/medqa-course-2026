"""注入日常常见病：词典实体 + 别名 + Neo4j Disease/Drug 与 HAS_DRUG 连边。

用法：python inject_common_diseases.py
可重复执行：已存在的实体只补齐属性，不会重复建节点。
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from neo4j import GraphDatabase

from config import (DICT_PATH, NEO4J_PASSWORD, NEO4J_URI, NEO4J_USER,
                    TERM_ALIAS_PATH)

# (名称, Disease/Symptom, 科室, 1~2 个常见 OTC/常用药)
COMMON = [
    ("鼻炎", "Disease", "耳鼻喉科", ["氯雷他定", "糠酸莫米松鼻喷雾剂"]),
    ("过敏性鼻炎", "Disease", "耳鼻喉科", ["氯雷他定", "西替利嗪"]),
    ("鼻窦炎", "Disease", "耳鼻喉科", ["阿莫西林", "桉柠蒎肠溶软胶囊"]),
    ("鼻出血", "Symptom", "耳鼻喉科", []),
    ("咽炎", "Disease", "耳鼻喉科", ["西地碘含片", "金嗓子喉片"]),
    ("扁桃体炎", "Disease", "耳鼻喉科", ["阿莫西林", "对乙酰氨基酚"]),
    ("中耳炎", "Disease", "耳鼻喉科", ["氧氟沙星滴耳液", "阿莫西林"]),
    ("外耳道炎", "Disease", "耳鼻喉科", ["氧氟沙星滴耳液"]),
    ("耳鸣", "Symptom", "耳鼻喉科", []),
    ("眩晕", "Symptom", "神经内科", []),
    ("胃炎", "Disease", "消化内科", ["奥美拉唑", "铝碳酸镁"]),
    ("慢性胃炎", "Disease", "消化内科", ["奥美拉唑", "铝碳酸镁"]),
    ("胃溃疡", "Disease", "消化内科", ["奥美拉唑", "雷贝拉唑"]),
    ("十二指肠溃疡", "Disease", "消化内科", ["奥美拉唑", "雷贝拉唑"]),
    ("胃食管反流病", "Disease", "消化内科", ["奥美拉唑", "莫沙必利"]),
    ("消化不良", "Disease", "消化内科", ["多潘立酮", "复方消化酶"]),
    ("腹泻", "Disease", "消化内科", ["蒙脱石散", "口服补液盐"]),
    ("便秘", "Symptom", "消化内科", ["乳果糖", "开塞露"]),
    ("肠炎", "Disease", "消化内科", ["蒙脱石散", "双歧杆菌三联活菌"]),
    ("阑尾炎", "Disease", "普外科", ["头孢克肟"]),
    ("痔疮", "Disease", "肛肠科", ["马应龙麝香痔疮膏", "地奥司明"]),
    ("肛裂", "Disease", "肛肠科", ["马应龙麝香痔疮膏"]),
    ("胆囊炎", "Disease", "肝胆外科", ["消炎利胆片"]),
    ("胆结石", "Disease", "肝胆外科", []),
    ("脂肪肝", "Disease", "消化内科", []),
    ("胰腺炎", "Disease", "消化内科", []),
    ("湿疹", "Disease", "皮肤科", ["氢化可的松乳膏", "氯雷他定"]),
    ("荨麻疹", "Disease", "皮肤科", ["氯雷他定", "西替利嗪"]),
    ("痤疮", "Disease", "皮肤科", ["阿达帕林凝胶", "过氧苯甲酰凝胶"]),
    ("毛囊炎", "Disease", "皮肤科", ["莫匹罗星软膏"]),
    ("带状疱疹", "Disease", "皮肤科", ["阿昔洛韦乳膏", "加巴喷丁"]),
    ("手足癣", "Disease", "皮肤科", ["特比萘芬乳膏", "联苯苄唑乳膏"]),
    ("灰指甲", "Disease", "皮肤科", ["阿莫罗芬搽剂"]),
    ("银屑病", "Disease", "皮肤科", ["卡泊三醇软膏"]),
    ("白癜风", "Disease", "皮肤科", []),
    ("脱发", "Symptom", "皮肤科", ["米诺地尔酊"]),
    ("斑秃", "Disease", "皮肤科", ["米诺地尔酊"]),
    ("冻疮", "Disease", "皮肤科", ["冻疮膏"]),
    ("疥疮", "Disease", "皮肤科", ["硫软膏"]),
    ("烧烫伤", "Disease", "烧伤科", ["湿润烧伤膏"]),
    ("痛风", "Disease", "内分泌科", ["布洛芬", "秋水仙碱"]),
    ("高尿酸血症", "Disease", "内分泌科", ["非布司他"]),
    ("高血压", "Disease", "心血管内科", ["氨氯地平", "缬沙坦"]),
    ("低血压", "Disease", "心血管内科", []),
    ("冠心病", "Disease", "心血管内科", ["阿司匹林", "硝酸甘油"]),
    ("心绞痛", "Disease", "心血管内科", ["硝酸甘油", "美托洛尔"]),
    ("高血脂", "Disease", "心血管内科", ["阿托伐他汀"]),
    ("心律失常", "Disease", "心血管内科", ["美托洛尔"]),
    ("心肌梗死", "Disease", "心血管内科", ["阿司匹林", "硝酸甘油"]),
    ("脑梗死", "Disease", "神经内科", ["阿司匹林", "阿托伐他汀"]),
    ("偏头痛", "Disease", "神经内科", ["布洛芬", "对乙酰氨基酚"]),
    ("紧张型头痛", "Disease", "神经内科", ["布洛芬", "对乙酰氨基酚"]),
    ("失眠", "Disease", "神经内科", ["褪黑素", "安神补脑液"]),
    ("坐骨神经痛", "Disease", "骨科风湿科", ["布洛芬", "甲钴胺"]),
    ("颈椎病", "Disease", "骨科风湿科", ["布洛芬", "甲钴胺"]),
    ("腰椎间盘突出", "Disease", "骨科风湿科", ["布洛芬", "甲钴胺"]),
    ("腰肌劳损", "Disease", "骨科风湿科", ["双氯芬酸二乙胺乳胶剂"]),
    ("肩周炎", "Disease", "骨科风湿科", ["布洛芬", "双氯芬酸二乙胺乳胶剂"]),
    ("腱鞘炎", "Disease", "骨科风湿科", ["双氯芬酸二乙胺乳胶剂"]),
    ("关节炎", "Disease", "骨科风湿科", ["布洛芬", "双氯芬酸二乙胺乳胶剂"]),
    ("骨关节炎", "Disease", "骨科风湿科", ["布洛芬", "氨基葡萄糖"]),
    ("类风湿关节炎", "Disease", "骨科风湿科", ["布洛芬", "甲氨蝶呤"]),
    ("骨质疏松", "Disease", "骨科风湿科", ["碳酸钙D3", "阿仑膦酸钠"]),
    ("骨质增生", "Disease", "骨科风湿科", ["布洛芬"]),
    ("骨折", "Disease", "骨科风湿科", ["碳酸钙D3"]),
    ("扭伤", "Disease", "骨科风湿科", ["双氯芬酸二乙胺乳胶剂"]),
    ("股骨头坏死", "Disease", "骨科风湿科", ["布洛芬"]),
    ("静脉曲张", "Disease", "血管外科", ["地奥司明"]),
    ("血栓性静脉炎", "Disease", "血管外科", ["地奥司明"]),
    ("尿路感染", "Disease", "泌尿外科", ["左氧氟沙星", "头孢克肟"]),
    ("肾结石", "Disease", "泌尿外科", ["坦索罗辛"]),
    ("前列腺炎", "Disease", "泌尿外科", ["左氧氟沙星", "坦索罗辛"]),
    ("前列腺增生", "Disease", "泌尿外科", ["坦索罗辛", "非那雄胺"]),
    ("痛经", "Disease", "妇科", ["布洛芬"]),
    ("月经不调", "Disease", "妇科", []),
    ("阴道炎", "Disease", "妇科", ["克霉唑阴道片", "甲硝唑"]),
    ("盆腔炎", "Disease", "妇科", ["左氧氟沙星", "甲硝唑"]),
    ("乳腺增生", "Disease", "乳腺外科", []),
    ("甲状腺结节", "Disease", "内分泌科", []),
    ("甲状腺功能亢进", "Disease", "内分泌科", ["甲巯咪唑"]),
    ("甲状腺功能减退", "Disease", "内分泌科", ["左甲状腺素钠"]),
    ("糖尿病", "Disease", "内分泌科", ["二甲双胍", "阿卡波糖"]),
    ("2型糖尿病", "Disease", "内分泌科", ["二甲双胍", "阿卡波糖"]),
    ("贫血", "Disease", "血液科", ["琥珀酸亚铁", "维生素B12"]),
    ("过敏性紫癜", "Disease", "血液科", ["氯雷他定"]),
    ("哮喘", "Disease", "呼吸内科", ["沙丁胺醇气雾剂", "布地奈德"]),
    ("支气管炎", "Disease", "呼吸内科", ["氨溴索", "右美沙芬"]),
    ("慢性阻塞性肺疾病", "Disease", "呼吸内科", ["噻托溴铵", "沙美特罗替卡松"]),
    ("肺炎", "Disease", "呼吸内科", ["阿莫西林", "左氧氟沙星"]),
    ("肺结核", "Disease", "呼吸内科", ["异烟肼", "利福平"]),
    ("咳嗽", "Symptom", "呼吸内科", ["右美沙芬", "氨溴索"]),
    ("发热", "Symptom", "内科", ["对乙酰氨基酚", "布洛芬"]),
    ("头痛", "Symptom", "神经内科", ["布洛芬", "对乙酰氨基酚"]),
    ("头晕", "Symptom", "神经内科", []),
    ("乏力", "Symptom", "内科", []),
    ("恶心", "Symptom", "消化内科", []),
    ("呕吐", "Symptom", "消化内科", []),
    ("腹胀", "Symptom", "消化内科", ["多潘立酮"]),
    ("腹痛", "Symptom", "消化内科", []),
    ("反酸", "Symptom", "消化内科", ["奥美拉唑", "铝碳酸镁"]),
    ("打嗝", "Symptom", "消化内科", []),
    ("口臭", "Symptom", "口腔科", []),
    ("牙周炎", "Disease", "口腔科", ["氯己定含漱液", "甲硝唑"]),
    ("龋齿", "Disease", "口腔科", []),
    ("智齿冠周炎", "Disease", "口腔科", ["甲硝唑", "布洛芬"]),
    ("口腔溃疡", "Disease", "口腔科", ["口腔溃疡贴", "维生素B2"]),
    ("结膜炎", "Disease", "眼科", ["左氧氟沙星滴眼液", "人工泪液"]),
    ("干眼症", "Disease", "眼科", ["人工泪液", "玻璃酸钠滴眼液"]),
    ("麦粒肿", "Disease", "眼科", ["左氧氟沙星滴眼液"]),
    ("飞蚊症", "Symptom", "眼科", []),
    ("中暑", "Disease", "急诊科", ["口服补液盐"]),
    ("晕车", "Disease", "急诊科", ["茶苯海明"]),
    ("肥胖症", "Disease", "内分泌科", ["奥利司他"]),
    ("营养不良", "Disease", "营养科", []),
    ("维生素缺乏症", "Disease", "营养科", ["维生素C", "维生素B族"]),
]

ALIASES = {
    "拉肚子": "腹泻", "闹肚子": "腹泻", "流鼻涕": "鼻炎", "鼻子不通": "鼻炎",
    "胃疼": "胃炎", "胃痛": "胃炎", "胃不舒服": "胃炎", "烧心": "胃食管反流病",
    "皮肤痒": "湿疹", "起风团": "荨麻疹", "风疹块": "荨麻疹", "痘痘": "痤疮",
    "脚气": "手足癣", "灰指甲": "灰指甲", "腰疼": "腰椎间盘突出", "腰突": "腰椎间盘突出",
    "脖子疼": "颈椎病", "脖子痛": "颈椎病", "睡不着": "失眠", "牙疼": "牙周炎",
    "耳朵疼": "中耳炎", "红眼病": "结膜炎", "大便干": "便秘", "上火": "口腔溃疡",
    "尿酸高": "高尿酸血症", "血压高": "高血压", "血糖高": "糖尿病", "血脂高": "高血脂",
    "心口疼": "心绞痛", "头晕眼花": "眩晕", "中暑": "中暑",
}


def update_dict() -> dict:
    data = json.loads(Path(DICT_PATH).read_text(encoding="utf-8"))
    added, updated = [], []
    for name, kind, dept, _ in COMMON:
        if name not in data:
            data[name] = {"type": kind, "cn": "疾病" if kind == "Disease" else "症状",
                          "dept": dept}
            added.append(name)
        elif isinstance(data[name], dict):
            data[name].setdefault("type", kind)
            data[name].setdefault("dept", dept)
            updated.append(name)
    Path(DICT_PATH).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    aliases = {}
    if Path(TERM_ALIAS_PATH).exists():
        aliases = json.loads(Path(TERM_ALIAS_PATH).read_text(encoding="utf-8"))
    alias_added = 0
    for src, target in ALIASES.items():
        if target in data:
            aliases[src] = target
            alias_added += 1
    Path(TERM_ALIAS_PATH).write_text(json.dumps(aliases, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"added": len(added), "updated": len(updated), "alias_added": alias_added,
            "disease_total": sum(1 for v in data.values()
                                 if isinstance(v, dict) and v.get("type") == "Disease"),
            "symptom_total": sum(1 for v in data.values()
                                 if isinstance(v, dict) and v.get("type") == "Symptom")}


def inject_graph() -> dict:
    records = [{"name": name, "kind": kind, "dept": dept, "drugs": drugs}
               for name, kind, dept, drugs in COMMON]
    diseases = [row for row in records if row["kind"] == "Disease"]
    symptoms = [row for row in records if row["kind"] == "Symptom"]
    drv = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
    with drv.session() as s:
        for i in range(0, len(diseases), 100):
            chunk = diseases[i:i + 100]
            s.run(
                """
                UNWIND $rows AS row
                MERGE (d:Disease {name: row.name})
                SET d.type = 'Disease', d.dept = row.dept,
                    d.source = coalesce(d.source, '日常常见病扩充'),
                    d.url = coalesce(d.url, 'https://m.dayi.org.cn/search?keyword=' + row.name)
                """, rows=chunk)
            s.run(
                """
                UNWIND $rows AS row
                UNWIND row.drugs AS drug
                MERGE (d:Disease {name: row.name})
                MERGE (p:Drug {name: drug})
                MERGE (d)-[r:HAS_DRUG]->(p)
                SET r.source = '日常常见病扩充', r.source_doc = 'inject_common_diseases'
                """, rows=chunk)
        for i in range(0, len(symptoms), 100):
            s.run(
                """
                UNWIND $rows AS row
                MERGE (n:Symptom {name: row.name})
                SET n.type = 'Symptom', n.dept = row.dept,
                    n.source = coalesce(n.source, '日常常见病扩充')
                """, rows=symptoms[i:i + 100])
        labels = {r["label"]: r["c"] for r in s.run(
            "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS c")}
        rels = s.run("MATCH ()-[r:HAS_DRUG]->() RETURN count(r) AS c").single()["c"]
    drv.close()
    return {"disease": labels.get("Disease", 0), "symptom": labels.get("Symptom", 0),
            "drug": labels.get("Drug", 0), "has_drug": rels}


if __name__ == "__main__":
    print(json.dumps({"dict": update_dict(), "graph": inject_graph()},
                     ensure_ascii=False, indent=2))
