"""训练 NER 与意图分类模型，产出 best_model.pt / intent_model.pt / 指标与曲线。

数据全部来自自动标注：问句题库 + 实体词典最长匹配生成字符级 BIO 标注。
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import time

import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

from config import (
    INTENT_MAX_LEN, INTENT_VOCAB_PATH, MODEL_DIR, MODEL_PATH, INTENT_MODEL_PATH, TAG_PATH, VOCAB_PATH,
    MAX_SEQ_LEN, TRAIN_BATCH, TRAIN_EPOCHS, TRAIN_LR, TRAIN_MAX_SAMPLES, LOG_DIR, QUESTION_BANK,
)
from kb.question_bank import build_and_save, load_bank, ner_corpus
from ingest import load_clean_records
from models import BiLSTMNER, TextCNN
from segment import load_words, segment

logger = logging.getLogger("train")
if not logger.handlers:
    handler = logging.FileHandler(LOG_DIR / "train.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def augmented_bank(bank: list[dict]) -> list[dict]:
    """扩展训练措辞，不读取或复用挑战评测集。"""
    prefixes = ("", "请帮忙查询：", "我想了解一下，", "想咨询一个问题：", "麻烦解释一下，")
    suffixes = ("", "，请简单说明", "，能介绍一下吗", "，想看相关资料", "，谢谢")
    rows = []
    for item in bank:
        for index, prefix in enumerate(prefixes):
            row = dict(item)
            row["question"] = prefix + item["question"] + suffixes[index]
            # 同一基础题的扩展措辞始终属于同一分组。
            row["group"] = item["question"]
            rows.append(row)
    return rows


def _ner_rows(bank: list[dict]) -> list[dict]:
    from config import DICT_PATH
    dictionary = json.loads(DICT_PATH.read_text(encoding="utf-8"))
    names = sorted(dictionary, key=len, reverse=True)
    rows = []
    for item in bank:
        sentence = item["question"]
        tags = ["O"] * len(sentence)
        index = 0
        while index < len(sentence):
            hit = next((name for name in names if sentence.startswith(name, index)), None)
            if hit:
                label = dictionary[hit]["type"]
                tags[index] = "B-" + label
                for offset in range(index + 1, index + len(hit)):
                    tags[offset] = "I-" + label
                index += len(hit)
            else:
                index += 1
        rows.append({"text": sentence, "tags": tags, "group": item["group"]})
    # 非实体语境显式作为O监督，减少把问候、连接词整段认成疾病。
    for sentence in ("你好，想了解一些医学常识", "这个问题是什么意思", "麻烦提供相关资料",
                     "请帮忙查询一下，谢谢", "我最近在学习，能介绍一下吗"):
        rows.append({"text": sentence, "tags": ["O"] * len(sentence), "group": sentence})
    return rows


def grouped_split(rows: list[dict], fraction: float = 0.1):
    """同一基础问句的所有扩展只进同一集合，避免增强样本泄漏。"""
    groups = sorted({row["group"] for row in rows})
    random.Random(42).shuffle(groups)
    validation = set(groups[:max(1, int(len(groups) * fraction))])
    return ([row for row in rows if row["group"] not in validation],
            [row for row in rows if row["group"] in validation])


class NERDataset(Dataset):
    def __init__(self, rows, vocab, tags):
        self.rows, self.vocab, self.tags = rows, vocab, tags

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, idx):
        row = self.rows[idx]
        ids = [self.vocab.get(ch, self.vocab["<unk>"]) for ch in row["text"][:MAX_SEQ_LEN]]
        tag_ids = [self.tags.get(t, 0) for t in row["tags"][:MAX_SEQ_LEN]]
        pad = MAX_SEQ_LEN - len(ids)
        return torch.tensor(ids + [0] * pad), torch.tensor(tag_ids + [-100] * pad)


class IntentDataset(Dataset):
    def __init__(self, rows, vocab, word2id, labels):
        self.rows, self.vocab, self.word2id, self.labels = rows, vocab, word2id, labels

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, idx):
        row = self.rows[idx]
        words = segment(row["question"], self.vocab)[:INTENT_MAX_LEN]
        ids = [self.word2id.get(w, self.word2id["<unk>"]) for w in words] or [0]
        pad = INTENT_MAX_LEN - len(ids)
        return torch.tensor(ids + [0] * pad), torch.tensor(self.labels[row["intent"]])


def _f1(preds, golds) -> float:
    tp = sum(1 for p, g in zip(preds, golds) if p == g and p != 0)
    fp = sum(1 for p, g in zip(preds, golds) if p != g and p != 0)
    fn = sum(1 for p, g in zip(preds, golds) if p != g and g != 0)
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0


def train(epochs: int = TRAIN_EPOCHS, quick: bool = False) -> dict:
    random.seed(42)
    torch.manual_seed(42)
    torch.set_num_threads(2)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)

    records = load_clean_records()
    bank = build_and_save(records)
    bank = augmented_bank(bank)
    random.Random(42).shuffle(bank)
    if quick:
        bank = bank[:600]
    elif TRAIN_MAX_SAMPLES:
        bank = bank[:TRAIN_MAX_SAMPLES]
    ner_rows = _ner_rows(bank)
    if not ner_rows:
        raise RuntimeError("没有可用的 NER 训练数据")

    chars = sorted({ch for row in ner_rows for ch in row["text"]})
    vocab = {ch: i + 1 for i, ch in enumerate(chars)}
    vocab["<pad>"], vocab["<unk>"] = 0, len(vocab) + 1
    tags_list = ["O", "B-Disease", "I-Disease", "B-Drug", "I-Drug", "B-Symptom", "I-Symptom", "B-Check", "I-Check", "B-Prevent", "I-Prevent"]
    tags = {t: i for i, t in enumerate(tags_list)}
    id2tag = {i: t for t, i in tags.items()}
    (MODEL_DIR / "vocab.json").write_text(json.dumps(vocab, ensure_ascii=False), encoding="utf-8")
    (MODEL_DIR / "tags.json").write_text(json.dumps(tags_list, ensure_ascii=False), encoding="utf-8")

    train_rows, val_rows = grouped_split(ner_rows)
    ner_loader = DataLoader(NERDataset(train_rows, vocab, tags), batch_size=TRAIN_BATCH, shuffle=True)
    ner_val = DataLoader(NERDataset(val_rows, vocab, tags), batch_size=TRAIN_BATCH)
    ner_model = BiLSTMNER(len(vocab) + 2, len(tags_list))
    ner_opt = torch.optim.Adam(ner_model.parameters(), lr=TRAIN_LR)
    # O 是有效训练标签，只有用于补齐长度的位置不参与损失。
    ner_loss = nn.CrossEntropyLoss(ignore_index=-100)

    # 意图数据
    words = load_words()
    tokens = set()
    for item in bank:
        tokens.update(segment(item["question"], words))
    word2id = {w: i + 1 for i, w in enumerate(sorted(tokens))}
    word2id["<pad>"], word2id["<unk>"] = 0, len(word2id) + 1
    intent_labels = {name: i for i, name in enumerate(sorted({x["intent"] for x in bank}))}
    (MODEL_DIR / "intent_vocab.json").write_text(json.dumps({
        "word2id": word2id, "labels": intent_labels,
    }, ensure_ascii=False), encoding="utf-8")
    itrain, ival = grouped_split(bank)
    intent_loader = DataLoader(IntentDataset(itrain, words, word2id, intent_labels), batch_size=TRAIN_BATCH, shuffle=True)
    intent_val = DataLoader(IntentDataset(ival, words, word2id, intent_labels), batch_size=TRAIN_BATCH)
    intent_model = TextCNN(len(word2id) + 2, len(intent_labels))
    intent_opt = torch.optim.Adam(intent_model.parameters(), lr=TRAIN_LR)
    intent_loss = nn.CrossEntropyLoss()

    curve = {"ner": [], "intent": []}
    best_ner = -1.0
    best_intent = -1.0
    checkpoint_events = []
    start = time.time()
    for epoch in range(1, epochs + 1):
        ner_model.train()
        total = 0.0
        for x, y in ner_loader:
            ner_opt.zero_grad()
            loss = ner_loss(ner_model(x).view(-1, len(tags_list)), y.view(-1))
            loss.backward()
            ner_opt.step()
            total += loss.item()
        ner_model.eval()
        preds, golds = [], []
        with torch.no_grad():
            for x, y in ner_val:
                valid = y != -100
                preds.extend(ner_model(x).argmax(-1)[valid].tolist())
                golds.extend(y[valid].tolist())
        ner_f1 = _f1(preds, golds)

        intent_model.train()
        itotal = 0.0
        for x, y in intent_loader:
            intent_opt.zero_grad()
            loss = intent_loss(intent_model(x), y)
            loss.backward()
            intent_opt.step()
            itotal += loss.item()
        intent_model.eval()
        ipreds, igolds = [], []
        with torch.no_grad():
            for x, y in intent_val:
                ipreds.extend(intent_model(x).argmax(-1).tolist())
                igolds.extend(y.tolist())
        iacc = sum(1 for p, g in zip(ipreds, igolds) if p == g) / max(1, len(igolds))
        curve["ner"].append({"epoch": epoch, "loss": round(total / max(1, len(ner_loader)), 4), "f1": ner_f1})
        curve["intent"].append({"epoch": epoch, "loss": round(itotal / max(1, len(intent_loader)), 4), "acc": round(iacc, 4)})
        logger.info("epoch=%s ner_loss=%.4f ner_f1=%.4f intent_loss=%.4f intent_acc=%.4f",
                    epoch, total / max(1, len(ner_loader)), ner_f1, itotal / max(1, len(intent_loader)), iacc)
        if ner_f1 > best_ner:
            best_ner = ner_f1
            torch.save(ner_model.state_dict(), MODEL_PATH)
            checkpoint_events.append({"model": "ner", "epoch": epoch, "metric": ner_f1})
        if iacc > best_intent:
            best_intent = iacc
            torch.save(intent_model.state_dict(), INTENT_MODEL_PATH)
            checkpoint_events.append({"model": "intent", "epoch": epoch, "metric": iacc})

    (MODEL_DIR / "checkpoint_events.json").write_text(json.dumps(checkpoint_events), encoding="utf-8")
    metrics = {
        "ner_f1": best_ner, "intent_acc": round(best_intent, 4),
        "train_size": len(train_rows), "val_size": len(val_rows), "intent_train": len(itrain),
        "intent_val": len(ival), "epochs": epochs, "seconds": round(time.time() - start, 1),
        "question_bank": len(bank), "dataset_docs": len(records),
        "corpus_source": str(QUESTION_BANK),
        "ner_metric": "token_micro_f1",
        "validation": "按基础问句分组划分，扩展措辞不跨训练/验证；实体和模板仍可重叠，非临床泛化证明",
    }
    (MODEL_DIR / "train_curve.json").write_text(json.dumps(curve, ensure_ascii=False, indent=2), encoding="utf-8")
    (MODEL_DIR / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    sample = [{"text": r["text"], "tags": r["tags"]} for r in ner_rows[:200]]
    with (LOG_DIR / "ner_train_sample.jsonl").open("w", encoding="utf-8") as f:
        for row in sample:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    logger.info("train done %s", metrics)
    return metrics


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=TRAIN_EPOCHS)
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    print(json.dumps(train(args.epochs, args.quick), ensure_ascii=False, indent=2))
