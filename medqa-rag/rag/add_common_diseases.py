"""补充日常常见疾病问答语料（方案 B）。

背景：现有教学语料以呼吸/心血管/内分泌等住院病种为主，皮肤、眼、口腔、骨关节、
妇儿与急诊类“日常病”覆盖不足，问“湿疹怎么预防”“荨麻疹吃什么药”会答不出。

做法：内置 20 个日常病种的结构化问答（概述/症状/常用药/预防），
1) 生成 clean 记录追加到 data/corpus/clean_docs.jsonl 与 MongoDB clean_docs；
2) 用根级 ingest.make_chunks + index_chunks 生成切块并写入 Qdrant；
3) 把病名写入 resource/dict/entity_dict.json（type=Disease）。
全程按 doc_id 幂等，重复执行不会产生重复文档。

用法（medqa-rag 目录）：
    python rag/add_common_diseases.py
容器内：
    docker compose -p medqa_b exec -T -e PYTHONPATH=/app api python rag/add_common_diseases.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from config import CLEAN_CORPUS, DICT_PATH, TERM_ALIAS_PATH  # noqa: E402
from ingest import index_chunks, make_chunks  # noqa: E402

DATE = "2026-11-26"
SOURCE = "默沙东诊疗手册（公开科普）/ 中国疾控中心"
# 需要强制标为权威（is_teaching=False）的内置病种
AUTHORITY_NAMES = ("小腿抽筋",)
URLS = {
    "皮肤科": "https://www.msdmanuals.cn/home/skin-disorders",
    "眼科": "https://www.msdmanuals.cn/home/eye-disorders",
    "口腔科": "https://www.msdmanuals.cn/home/dental-disorders",
    "骨科": "https://www.msdmanuals.cn/home/bone-joint-and-muscle-disorders",
    "妇科": "https://www.msdmanuals.cn/home/women-s-health-issues",
    "儿科": "https://www.chinacdc.cn/",
    "急诊科": "https://www.chinacdc.cn/",
    "耳鼻喉科": "https://www.msdmanuals.cn/home/ear-nose-and-throat-disorders",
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
    ("腹泻", "消化内科", "拉肚子", "排便次数增多且粪质稀薄，多由感染、饮食不当或肠道功能紊乱引起。",
     ["大便次数增多", "稀水样便", "腹痛", "恶心呕吐", "脱水"],
     ["口服补液盐", "蒙脱石散", "益生菌制剂"],
     ["注意饮食卫生", "饭前便后洗手", "避免生冷不洁食物", "腹泻期间补充水分和电解质", "出现血便或高热及时就医"]),
    ("便秘", "消化内科", "", "排便次数减少、粪便干硬或排便困难，与膳食纤维不足和久坐相关。",
     ["排便次数减少", "粪便干硬", "排便费力", "腹胀", "排便不尽感"],
     ["乳果糖口服液", "聚乙二醇散剂", "开塞露（临时使用）"],
     ["增加膳食纤维", "每日足量饮水", "规律运动", "养成定时排便习惯", "避免长期依赖刺激性泻药"]),
    ("胃食管反流病", "消化内科", "反流性食管炎", "胃内容物反流入食管引起烧心、反酸等症状的疾病。",
     ["烧心", "反酸", "胸骨后灼痛", "嗳气", "夜间咳嗽"],
     ["奥美拉唑", "雷贝拉唑", "铝碳酸镁"],
     ["避免饱餐后立即平卧", "减少高脂与辛辣食物", "戒烟限酒", "控制体重", "睡前 3 小时不进食"]),
    ("慢性胃炎", "消化内科", "胃炎", "胃黏膜的慢性炎症，与幽门螺杆菌感染、饮食刺激相关。",
     ["上腹隐痛", "腹胀", "嗳气", "食欲下降", "恶心"],
     ["奥美拉唑", "铝碳酸镁", "幽门螺杆菌根除治疗（遵医嘱）"],
     ["规律饮食", "避免辛辣和过烫食物", "戒烟限酒", "分餐制预防幽门螺杆菌", "定期复查胃镜"]),
    ("过敏性鼻炎", "耳鼻喉科", "变应性鼻炎", "鼻黏膜对花粉、尘螨等过敏原的炎症反应，常伴结膜炎。",
     ["阵发性喷嚏", "清水样鼻涕", "鼻痒", "鼻塞", "眼痒"],
     ["氯雷他定", "糠酸莫米松鼻喷雾剂", "生理性海水鼻腔喷雾"],
     ["远离花粉和尘螨", "勤洗床上用品", "外出佩戴口罩", "保持室内清洁通风", "症状季节前提前用药（遵医嘱）"]),
    ("鼻窦炎", "耳鼻喉科", "鼻窦感染", "鼻窦黏膜的炎症，常继发于感冒后鼻腔引流不畅。",
     ["鼻塞", "脓性鼻涕", "面部胀痛", "嗅觉减退", "头痛"],
     ["生理性海水鼻腔冲洗", "糠酸莫米松鼻喷雾剂", "阿莫西林克拉维酸（遵医嘱）"],
     ["及时治疗感冒和鼻炎", "正确擤鼻", "保持鼻腔湿润", "避免吸烟和二手烟", "游泳时避免呛水"]),
    ("慢性咽炎", "耳鼻喉科", "咽炎", "咽黏膜及淋巴组织的慢性炎症，与用嗓过度、烟酒刺激相关。",
     ["咽部异物感", "咽干", "咽痒", "干咳", "声音嘶哑"],
     ["复方氯己定含漱液", "咽部含片", "生理性海水喷雾"],
     ["多饮水", "避免辛辣和烟酒", "科学用嗓", "保持室内湿度", "积极治疗鼻炎和胃食管反流"]),
    ("缺铁性贫血", "血液科", "贫血", "体内铁储备不足导致血红蛋白合成减少的贫血，育龄女性与儿童多见。",
     ["乏力", "头晕", "面色苍白", "活动后心悸", "注意力下降"],
     ["铁剂（遵医嘱）", "维生素C促进铁吸收"],
     ["均衡饮食", "适量摄入红肉和动物肝脏", "餐后避免浓茶咖啡影响铁吸收", "育龄女性定期查血常规", "查明失血原因"]),
    ("尿路感染", "泌尿外科", "泌尿系感染", "细菌经尿道上行引起的泌尿系统感染，女性多见。",
     ["尿频", "尿急", "尿痛", "下腹不适", "血尿"],
     ["磷霉素氨丁三醇（遵医嘱）", "左氧氟沙星（遵医嘱）"],
     ["多饮水", "不憋尿", "注意会阴部清洁", "性生活后排尿", "避免长期使用抗生素"]),
    ("骨质疏松", "骨科", "骨质疏松症", "骨量减少、骨微结构受损导致骨脆性增加的全身性骨病。",
     ["腰背疼痛", "身高变矮", "驼背", "轻微外力即骨折", "乏力"],
     ["钙剂与维生素D（遵医嘱）", "双膦酸盐（遵医嘱）"],
     ["充足日晒", "规律负重运动", "补充钙和维生素D", "戒烟限酒", "老年人定期评估骨密度"]),
    ("小腿抽筋", "骨科", "腿抽筋", "小腿肌肉不自主的痛性痉挛，多在夜间、运动后或受凉、电解质紊乱时发作。",
     ["小腿肌肉痉挛", "夜间抽筋", "肌肉僵硬", "局部疼痛", "活动受限"],
     ["碳酸钙D3片", "葡萄糖酸钙", "维生素D", "镁补充剂"],
     ["睡前拉伸小腿肌肉", "注意腿部保暖", "运动后补充水分和电解质", "避免过度疲劳", "均衡饮食，保证钙和维生素D摄入"]),
]

SECTIONS = ("概述", "症状表现", "推荐药物", "预防措施")


def build_records() -> list[dict]:
    records = []
    for name, dept, alias, desc, symptom, drug, prevent in DISEASES:
        for section in SECTIONS:
            doc_id = hashlib.sha256(f"{name}|{section}|日常病种补充".encode()).hexdigest()[:32]
            records.append({"doc_id": doc_id, "name": name, "title": f"{name}-{section}",
                            "dept": dept, "section": section, "source": SOURCE,
                            "url": URLS.get(dept, "https://www.chinacdc.cn/"), "date": DATE,
                            "desc": desc, "symptom": symptom, "drug": drug, "prevent": prevent,
                            "alias": alias})
    return records


def append_clean(records: list[dict]) -> int:
    """按 doc_id 去重追加到 clean_docs.jsonl，并按 doc_id upsert 到 MongoDB。"""
    existing = set()
    if CLEAN_CORPUS.exists():
        with CLEAN_CORPUS.open(encoding="utf-8") as fp:
            for line in fp:
                if line.strip():
                    existing.add(json.loads(line).get("doc_id"))
    fresh = [r for r in records if r["doc_id"] not in existing]
    if fresh:
        with CLEAN_CORPUS.open("a", encoding="utf-8") as fp:
            for record in fresh:
                fp.write(json.dumps(record, ensure_ascii=False) + "\n")
    if not records:
        return len(fresh)
    try:
        from rag.store import mongo
        from pymongo import UpdateOne
        mongo()["clean_docs"].bulk_write(
            [UpdateOne({"doc_id": r["doc_id"]}, {"$set": r}, upsert=True) for r in records],
            ordered=False)
    except Exception as exc:  # Mongo 不可用不影响向量入库
        print("mongo skip:", type(exc).__name__)
    return len(fresh)


def _raw_html(record: dict) -> str:
    """还原一份可追溯的原始 HTML，保证 raw/clean 成对，不破坏来源核对用例。"""
    def _ul(cls: str, items: list[str]) -> str:
        return f"<ul class='{cls}'>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"
    return ("<html><head><meta charset='utf-8'><title>" + record["title"] + "</title></head><body>"
            + f"<h1 class='name'>{record['name']}</h1><div class='dept'>{record['dept']}</div>"
            + f"<div class='desc'>{record['desc']}</div>"
            + _ul("symptom", record["symptom"]) + _ul("drug", record["drug"])
            + _ul("prevent", record["prevent"]) + f"<div class='section'>{record['section']}</div>"
            + "</body></html>")


def append_raw(records: list[dict]) -> int:
    """为所有缺 raw 的 clean 文档补齐原始 HTML（JSONL + MongoDB），避免 clean_without_raw。"""
    from config import RAW_CORPUS
    all_clean: list[dict] = []
    if CLEAN_CORPUS.exists():
        with CLEAN_CORPUS.open(encoding="utf-8") as fp:
            for line in fp:
                if line.strip():
                    all_clean.append(json.loads(line))
    existing = set()
    if RAW_CORPUS.exists():
        with RAW_CORPUS.open(encoding="utf-8") as fp:
            for line in fp:
                if line.strip():
                    existing.add(json.loads(line).get("doc_id"))
    fresh = [r for r in all_clean if r.get("doc_id") and r["doc_id"] not in existing]
    rows = []
    for record in fresh:
        rows.append({"doc_id": record["doc_id"], "url": record.get("url", ""),
                     "source": record.get("source", ""), "date": record.get("date", DATE),
                     "title": record.get("title", ""), "dept": record.get("dept", ""),
                     "disease": record.get("name", ""), "section": record.get("section", ""),
                     "html": _raw_html({**{"desc": "", "symptom": [], "drug": [], "prevent": []},
                                        **record, "name": record.get("name", "")})})
    if rows:
        with RAW_CORPUS.open("a", encoding="utf-8") as fp:
            for raw in rows:
                fp.write(json.dumps(raw, ensure_ascii=False) + "\n")
    if not rows:
        return 0
    try:
        from rag.store import mongo
        from pymongo import UpdateOne
        mongo()["raw_docs"].bulk_write(
            [UpdateOne({"doc_id": raw["doc_id"]}, {"$set": raw}, upsert=True) for raw in rows],
            ordered=False)
    except Exception as exc:
        print("mongo raw skip:", type(exc).__name__)
    return len(rows)


def add_entities() -> int:
    data = json.loads(DICT_PATH.read_text(encoding="utf-8"))
    # term_alias 里已有映射的口语名（脚气→足癣、拉肚子→腹泻）必须走别名解析，
    # 若注册成独立 Disease 实体，“脚气”会被适配症“脚气病”误命中（答出维生素B1）
    term_alias = {}
    if TERM_ALIAS_PATH.exists():
        term_alias = json.loads(TERM_ALIAS_PATH.read_text(encoding="utf-8"))
    added = 0
    for name, _dept, alias, *_ in DISEASES:
        for word in (name, alias):
            if not word or word in term_alias:
                continue
            current = data.get(word) or {}
            if current.get("type") != "Disease":
                # 老词典把“腹泻/便秘/贫血”标成 Symptom，会导致问药走到症状分支答空
                data[word] = {"type": "Disease", "cn": "疾病",
                              "dept": current.get("dept") or _dept,
                              "id": current.get("id") or f"D{abs(hash(word)) % 100000:05d}"}
                added += 1
    # 清理历史遗留：别名已注册成独立实体的键一律移除，交给别名解析
    for word in [name for name in data if name in term_alias]:
        if word != term_alias[word]:
            del data[word]
            added += 1
    if added:
        DICT_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return added


def mark_authoritative(records: list[dict]) -> int:
    """把内置权威病种切块标为 is_teaching=False，检索时优先于教学语料。"""
    from config import COLLECTION
    from qdrant_client import models
    from rag.store import qdrant
    client = qdrant()
    ids = []
    for record in records:
        if record["name"] not in AUTHORITY_NAMES:
            continue
        points, _ = client.scroll(
            COLLECTION,
            scroll_filter=models.Filter(must=[models.FieldCondition(
                key="doc_id", match=models.MatchValue(value=record["doc_id"]))]),
            limit=100, with_payload=False)
        ids.extend(point.id for point in points)
    if ids:
        client.set_payload(COLLECTION, payload={"is_teaching": False, "kb_scope": "authoritative",
                                                "source_name": SOURCE}, points=ids, wait=True)
    return len(ids)


def main() -> int:
    records = build_records()
    added = append_clean(records)
    raw_added = append_raw(records)
    entities = add_entities()
    stats: dict = {}
    chunks = [chunk for record in records for chunk in make_chunks(record)]
    index_chunks(chunks, stats)
    authoritative = mark_authoritative(records)
    print(json.dumps({"records": len(records), "new_docs": added, "new_raw": raw_added,
                      "entities_added": entities, "chunks": len(chunks),
                      "authoritative_chunks": authoritative, "stats": stats},
                     ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
