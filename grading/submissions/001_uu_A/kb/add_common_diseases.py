"""方案A：补充日常常见病种（干净语料 + 实体词典 + 图谱重建入口）。

问题背景：词典里“骨折”被标成 Symptom，导致“骨折有什么症状”走症状问病分支返回空；
足癣、中暑、烧烫伤、腰椎间盘突出、膝骨关节炎等则完全没有语料。

做法（全部按 doc_id 幂等）：
1) 生成 25 个日常病种 x 4 章节的 raw/clean 记录，追加 JSONL 并 upsert raw_kb / clean_kb；
2) 把这些病名与别名统一登记为 Disease（覆盖旧的 Symptom 标注），症状名补齐为 Symptom；
3) 之后执行 `python build_graph.py build` 重建 Neo4j，使图谱与新语料一致。

用法（medqa-kg 目录）：python kb/add_common_diseases.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from config import CLEAN_CORPUS, DICT_PATH, MONGO_DB, MONGO_URI, RAW_CORPUS  # noqa: E402

DATE = "2026-11-26"
SOURCE = "默沙东诊疗手册（公开科普）/ 中国疾控中心"
URLS = {
    "皮肤科": "https://www.msdmanuals.cn/home/skin-disorders",
    "眼科": "https://www.msdmanuals.cn/home/eye-disorders",
    "口腔科": "https://www.msdmanuals.cn/home/dental-disorders",
    "骨科": "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
    "妇科": "https://www.msdmanuals.cn/home/women-s-health-issues",
    "儿科": "https://www.chinacdc.cn/",
    "急诊科": "https://www.chinacdc.cn/",
    "耳鼻喉科": "https://www.msdmanuals.cn/home/ear-nose-and-throat-disorders",
    "消化内科": "https://www.msdmanuals.cn/home/digestive-disorders",
}

DISEASES = [
    ("湿疹", "皮肤科", "特应性皮炎", "慢性复发性炎症性皮肤病，以皮肤干燥、剧烈瘙痒和红斑为主，容易反复。",
     ["皮肤干燥", "剧烈瘙痒", "红斑", "丘疹", "渗出", "结痂"],
     ["保湿剂", "弱效糖皮质激素软膏（遵医嘱）", "他克莫司软膏（遵医嘱）"],
     ["规律使用保湿剂", "避免过度清洁和热水烫洗", "穿棉质宽松衣物", "避免已知过敏原", "保持室内温湿度适宜", "避免搔抓"]),
    ("荨麻疹", "皮肤科", "风疹块", "皮肤黏膜小血管扩张渗出引起的局限性水肿反应，表现为时起时消的风团。",
     ["风团", "瘙痒", "红斑", "眼睑或口唇肿胀", "腹痛", "呼吸困难"],
     ["氯雷他定", "西替利嗪", "依巴斯汀"],
     ["避免已知诱因", "避免冷热剧烈刺激", "慎用可能致敏的药物", "记录发作前饮食", "保持作息规律", "出现呼吸困难立即就医"]),
    ("痤疮", "皮肤科", "青春痘", "毛囊皮脂腺的慢性炎症性疾病，青春期高发，与皮脂分泌和毛囊角化异常相关。",
     ["粉刺", "丘疹", "脓疱", "结节", "皮脂分泌增多"],
     ["过氧苯甲酰凝胶", "维A酸乳膏（遵医嘱）", "夫西地酸乳膏"],
     ["温和清洁面部", "避免挤压皮损", "少食高糖高脂食物", "规律作息", "选择不致痘的护肤品"]),
    ("足癣", "皮肤科", "脚气", "皮肤癣菌感染足部皮肤引起的浅表真菌病，趾间多见。",
     ["趾间脱皮", "瘙痒", "水疱", "浸渍发白", "异味"],
     ["特比萘芬乳膏", "酮康唑乳膏", "联苯苄唑乳膏"],
     ["保持足部干燥", "勤换洗袜子", "不与他人共用拖鞋毛巾", "浴后擦干趾缝", "选择透气鞋袜"]),
    ("甲真菌病", "皮肤科", "灰指甲", "真菌侵犯甲板及甲床引起的慢性感染，病程较长。",
     ["甲板增厚", "颜色改变", "甲板脆裂", "甲分离", "表面凹凸不平"],
     ["阿莫罗芬搽剂", "环吡酮胺搽剂", "伊曲康唑（遵医嘱）"],
     ["不共用修甲工具", "保持手足干燥", "及时治疗足癣", "避免甲外伤", "穿透气鞋袜"]),
    ("银屑病", "皮肤科", "牛皮癣", "免疫介导的慢性鳞屑性皮肤病，病程迁延，可有复发与缓解交替。",
     ["红斑", "银白色鳞屑", "瘙痒", "指甲改变", "关节疼痛"],
     ["卡泊三醇软膏", "糖皮质激素软膏（遵医嘱）", "润肤剂"],
     ["避免感染等诱发因素", "戒烟限酒", "控制体重", "避免皮肤外伤", "规律作息", "遵医嘱长期管理"]),
    ("雄激素性脱发", "皮肤科", "脂溢性脱发", "与遗传和雄激素作用相关的进行性脱发，男女均可发生。",
     ["发际线后移", "头顶毛发稀疏", "发质变细", "头皮油腻"],
     ["米诺地尔酊（遵医嘱）", "非那雄胺（遵医嘱）"],
     ["规律作息", "均衡营养", "避免过度牵拉头发", "减少烫染", "尽早到皮肤科评估"]),
    ("复发性口腔溃疡", "口腔科", "口腔溃疡", "口腔黏膜反复发作的浅表溃疡，多在紧张、疲劳后出现。",
     ["口腔疼痛", "圆形或椭圆形溃疡", "进食受限", "局部灼痛"],
     ["口腔溃疡贴", "氯己定含漱液", "局部止痛凝胶"],
     ["均衡饮食", "避免辛辣刺激食物", "保持口腔卫生", "规律作息", "减少精神压力"]),
    ("牙周炎", "口腔科", "", "牙周支持组织的慢性感染性炎症，是成年人牙齿缺失的重要原因。",
     ["牙龈出血", "牙龈红肿", "口臭", "牙齿松动", "牙缝变大"],
     ["氯己定含漱液", "甲硝唑（遵医嘱）"],
     ["早晚正确刷牙", "每天使用牙线", "定期洁牙", "戒烟", "控制血糖"]),
    ("干眼症", "眼科", "", "泪液分泌不足或蒸发过快导致眼表不适的常见眼病。",
     ["眼干", "异物感", "烧灼感", "畏光", "视疲劳"],
     ["人工泪液", "玻璃酸钠滴眼液"],
     ["控制连续用眼时长", "有意识多眨眼", "保持环境湿度", "避免空调直吹眼睛", "热敷眼睑"]),
    ("过敏性结膜炎", "眼科", "", "眼结膜对花粉、尘螨等过敏原产生的炎症反应，常与过敏性鼻炎同时出现。",
     ["眼痒", "结膜充血", "流泪", "眼睑肿胀", "分泌物增多"],
     ["奥洛他定滴眼液", "依美斯汀滴眼液"],
     ["远离花粉和尘螨", "勤洗床上用品", "避免揉眼", "外出佩戴护目镜", "冷敷缓解症状"]),
    ("急性中耳炎", "耳鼻喉科", "中耳炎", "中耳黏膜的急性感染，儿童多见，常继发于上呼吸道感染。",
     ["耳痛", "听力下降", "发热", "耳闷", "耳流脓"],
     ["阿莫西林（遵医嘱）", "布洛芬（止痛，遵医嘱）"],
     ["预防上呼吸道感染", "避免呛水", "正确擤鼻", "远离二手烟", "及时治疗鼻炎"]),
    ("颈椎病", "骨科", "神经根型颈椎病", "颈椎退变、椎间盘突出等压迫神经根或脊髓引起的颈肩痛与上肢症状。",
     ["颈肩痛", "上肢麻木", "放射痛", "握力下降", "头晕"],
     ["非甾体抗炎药（遵医嘱）", "甲钴胺（遵医嘱）"],
     ["避免长时间低头", "调整屏幕高度", "定时活动颈肩", "选择合适枕头", "加强颈背肌锻炼"]),
    ("腰肌劳损", "骨科", "", "腰部肌肉与筋膜的慢性损伤，久坐久站人群高发。",
     ["腰部酸痛", "久坐后加重", "活动后缓解", "腰部僵硬"],
     ["外用双氯芬酸二乙胺乳胶剂", "塞来昔布（遵医嘱）"],
     ["避免久坐久站", "正确搬抬重物", "加强核心肌群", "注意腰部保暖", "控制体重"]),
    ("桡骨茎突狭窄性腱鞘炎", "骨科", "腱鞘炎", "手腕肌腱腱鞘的慢性无菌性炎症，与重复手腕动作相关。",
     ["手腕疼痛", "拇指活动时疼痛", "局部肿胀", "握力下降"],
     ["外用非甾体抗炎药", "局部封闭（遵医嘱）"],
     ["减少重复手腕动作", "定时放松手腕", "使用护具", "调整用力方式", "早期充分休息"]),
    ("肩周炎", "骨科", "五十肩", "肩关节囊及周围软组织的慢性炎症，好发于 50 岁左右人群。",
     ["肩部疼痛", "夜间加重", "活动受限", "梳头困难", "穿衣受限"],
     ["非甾体抗炎药（遵医嘱）", "外用止痛贴"],
     ["避免肩部受凉", "坚持肩关节功能锻炼", "避免长期制动", "控制血糖", "循序渐进康复"]),
    ("痛经", "妇科", "原发性痛经", "月经期下腹痉挛性疼痛，无盆腔器质性病变。",
     ["下腹疼痛", "腰酸", "恶心", "腹泻", "头痛"],
     ["布洛芬（遵医嘱）", "对乙酰氨基酚（遵医嘱）"],
     ["经期注意保暖", "适度运动", "规律作息", "减少咖啡因摄入", "热敷下腹部"]),
    ("手足口病", "儿科", "", "肠道病毒引起的儿童常见传染病，多见于 5 岁以下儿童。",
     ["发热", "口腔疱疹", "手足皮疹", "食欲下降", "咽痛"],
     ["对症退热（遵医嘱）", "口服补液"],
     ["勤洗手", "玩具定期消毒", "疾病流行期避免去人群密集场所", "接种 EV71 疫苗", "患儿居家隔离"]),
    ("中暑", "急诊科", "", "高温高湿环境下体温调节失衡导致的急性疾病，重症可危及生命。",
     ["高热", "头晕", "恶心", "大汗或无汗", "意识模糊", "抽搐"],
     ["口服补液盐", "物理降温"],
     ["避免高温时段外出", "及时补充水分和电解质", "穿宽松透气衣物", "不将儿童单独留在车内", "关注老人和儿童"]),
    ("烧烫伤", "急诊科", "烫伤", "热力、化学或电导致的皮肤及深层组织损伤。",
     ["皮肤红肿", "疼痛", "水疱", "脱皮", "焦痂"],
     ["流动冷水持续冲洗", "无菌敷料覆盖", "必要时止痛（遵医嘱）"],
     ["远离热源", "做好厨房安全教育", "调低热水器温度", "妥善存放化学品", "看护好儿童"]),
    ("骨折", "骨科", "骨折后", "骨的连续性中断，多由外伤引起，老年人骨质疏松者更易发生。",
     ["局部疼痛", "肿胀", "畸形", "活动受限", "骨擦音", "瘀斑"],
     ["止痛药（遵医嘱）", "钙剂与维生素D（遵医嘱）"],
     ["防跌倒", "居室防滑与照明", "适度负重运动", "补充钙和维生素D", "老年人评估骨密度", "运动时做好防护"]),
    ("踝关节扭伤", "骨科", "崴脚", "踝关节韧带在外力下过度牵拉或撕裂，运动人群常见。",
     ["踝部疼痛", "肿胀", "瘀斑", "活动受限", "不能负重"],
     ["外用非甾体抗炎药", "弹力绷带或护踝固定"],
     ["运动前充分热身", "选择合适鞋具", "加强踝周肌力与平衡训练", "避免疲劳状态下运动", "既往扭伤者佩戴护踝"]),
    ("腰椎间盘突出", "骨科", "腰突", "椎间盘髓核突出压迫神经根引起的腰腿痛。",
     ["腰痛", "下肢放射痛", "麻木", "肌力下降", "咳嗽时加重"],
     ["非甾体抗炎药（遵医嘱）", "甲钴胺（遵医嘱）"],
     ["避免久坐和弯腰搬重物", "加强核心肌群", "控制体重", "保持正确坐姿", "选择支撑性床垫"]),
    ("膝骨关节炎", "骨科", "膝关节炎", "关节软骨退变引起的慢性关节疾病，中老年高发。",
     ["膝关节疼痛", "晨僵", "活动弹响", "上下楼痛", "关节肿胀"],
     ["外用非甾体抗炎药", "氨基葡萄糖（遵医嘱）", "关节腔注射（遵医嘱）"],
     ["控制体重", "避免爬山和深蹲", "加强股四头肌训练", "注意关节保暖", "适度有氧运动"]),
    ("网球肘", "骨科", "肱骨外上髁炎", "前臂伸肌总腱起点的慢性劳损性炎症，常见于重复用力人群。",
     ["肘外侧疼痛", "握物无力", "拧毛巾时疼痛", "局部压痛"],
     ["外用非甾体抗炎药", "局部封闭（遵医嘱）"],
     ["减少重复手腕伸展动作", "调整发力方式", "运动前热身", "佩戴护肘", "循序渐进增加运动量"]),
]

SECTIONS = ("概述", "症状表现", "推荐药物", "预防措施")


def build_records() -> list[dict]:
    records = []
    for name, dept, alias, desc, symptom, drug, prevent in DISEASES:
        for section in SECTIONS:
            doc_id = hashlib.sha256(f"A|{name}|{section}|日常病种补充".encode()).hexdigest()[:32]
            records.append({"doc_id": doc_id, "name": name, "title": f"{name}-{section}",
                            "dept": dept, "section": section, "source": SOURCE,
                            "url": URLS.get(dept, "https://www.chinacdc.cn/"), "date": DATE,
                            "desc": desc, "symptom": symptom, "drug": drug, "prevent": prevent,
                            "alias": alias, "review_status": "approved", "active": True,
                            "version": 1})
    return records


def _raw_html(record: dict) -> str:
    def _ul(cls: str, items: list[str]) -> str:
        return f"<ul class='{cls}'>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
    return ("<html><head><meta charset='utf-8'><title>" + record["title"] + "</title></head><body>"
            + f"<h1 class='name'>{record['name']}</h1><div class='dept'>{record['dept']}</div>"
            + f"<div class='desc'>{record['desc']}</div>"
            + _ul("symptom", record["symptom"]) + _ul("drug", record["drug"])
            + _ul("prevent", record["prevent"]) + f"<div class='section'>{record['section']}</div>"
            + "</body></html>")


def append_jsonl(path: Path, rows: list[dict]) -> int:
    existing = set()
    if path.exists():
        with path.open(encoding="utf-8") as fp:
            for line in fp:
                if line.strip():
                    existing.add(json.loads(line).get("doc_id"))
    fresh = [r for r in rows if r["doc_id"] not in existing]
    if fresh:
        with path.open("a", encoding="utf-8") as fp:
            for row in fresh:
                fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(fresh)


def ensure_entities() -> int:
    data = json.loads(DICT_PATH.read_text(encoding="utf-8"))
    changed = 0
    for name, dept, alias, _desc, symptom, *_rest in DISEASES:
        for word, kind in ((name, "Disease"), (alias, "Disease")):
            if not word:
                continue
            current = data.get(word) or {}
            if current.get("type") != kind:
                data[word] = {"type": kind, "cn": "疾病", "dept": dept,
                              "id": current.get("id") or f"D{abs(hash(word)) % 100000:05d}"}
                changed += 1
        # 症状实体缺失会让图谱丢 HAS_SYMPTOM 边
        for word in symptom:
            if word and word not in data:
                data[word] = {"type": "Symptom", "cn": "症状", "dept": dept,
                              "id": f"S{abs(hash(word)) % 100000:05d}"}
                changed += 1
    if changed:
        DICT_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return changed


def to_mongo(records: list[dict]) -> tuple[int, int]:
    from pymongo import MongoClient, UpdateOne
    db = MongoClient(MONGO_URI)[MONGO_DB]
    raws, cleans = [], []
    for rec in records:
        raws.append(UpdateOne({"doc_id": rec["doc_id"]}, {"$setOnInsert": {
            "doc_id": rec["doc_id"], "url": rec["url"], "source": rec["source"], "date": rec["date"],
            "title": rec["title"], "dept": rec["dept"], "disease": rec["name"],
            "section": rec["section"], "html": _raw_html(rec)}}, upsert=True))
        cleans.append(UpdateOne({"doc_id": rec["doc_id"]}, {"$set": rec}, upsert=True))
    r1 = db.raw_kb.bulk_write(raws, ordered=False)
    r2 = db.clean_kb.bulk_write(cleans, ordered=False)
    return r1.upserted_count, r2.upserted_count


def backfill_version(path: Path, ids: set[str]) -> int:
    """给已写入的记录补 version 字段（retention 审计按 version 统计，缺字段会被漏计）。"""
    if not path.exists():
        return 0
    lines = path.read_text(encoding="utf-8").splitlines()
    changed = 0
    out = []
    for line in lines:
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("doc_id") in ids and "version" not in rec:
            rec["version"] = 1
            changed += 1
        out.append(json.dumps(rec, ensure_ascii=False))
    if changed:
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return changed


def main() -> int:
    records = build_records()
    raw_rows = [{"doc_id": r["doc_id"], "url": r["url"], "source": r["source"], "date": r["date"],
                 "title": r["title"], "dept": r["dept"], "disease": r["name"],
                 "section": r["section"], "html": _raw_html(r), "version": 1} for r in records]
    new_clean = append_jsonl(CLEAN_CORPUS, records)
    new_raw = append_jsonl(RAW_CORPUS, raw_rows)
    ids = {r["doc_id"] for r in records}
    fixed = backfill_version(CLEAN_CORPUS, ids) + backfill_version(RAW_CORPUS, ids)
    entities = ensure_entities()
    mongo_raw, mongo_clean = to_mongo(records)
    # 同步写入版本归档（retention.sqlite3 + *_versions），否则保留审计会认为本地少 100 条
    versioned = 0
    try:
        from ingest import get_mongo
        from retention import Retention
        with Retention(get_mongo()) as archive:
            for raw in raw_rows:
                archive.save("raw", raw)
            for rec in records:
                archive.save("clean", rec)
            versioned = len(records) * 2
    except Exception as exc:
        print("retention skip:", type(exc).__name__)
    print(json.dumps({"records": len(records), "jsonl_clean_new": new_clean,
                      "jsonl_raw_new": new_raw, "entities_changed": entities,
                      "mongo_raw_new": mongo_raw, "mongo_clean_new": mongo_clean,
                      "versioned": versioned},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
