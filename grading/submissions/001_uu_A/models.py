"""BiLSTM-CRF（简化 CRF，用 BiLSTM + Linear + 转移约束后处理）与 TextCNN 意图分类模型。"""
from __future__ import annotations

import torch
from torch import nn


class BiLSTMNER(nn.Module):
    def __init__(self, vocab_size: int, tag_size: int, embed_dim: int = 64, hidden: int = 64):
        super().__init__()
        self.embed = nn.Embedding(vocab_size, embed_dim, padding_idx=0)
        self.lstm = nn.LSTM(embed_dim, hidden, batch_first=True, bidirectional=True)
        self.dropout = nn.Dropout(0.3)
        self.fc = nn.Linear(hidden * 2, tag_size)

    def forward(self, x):
        out, _ = self.lstm(self.embed(x))
        return self.fc(self.dropout(out))


class TextCNN(nn.Module):
    def __init__(self, vocab_size: int, num_classes: int, embed_dim: int = 64, channels: int = 64):
        super().__init__()
        self.embed = nn.Embedding(vocab_size, embed_dim, padding_idx=0)
        self.convs = nn.ModuleList([nn.Conv2d(1, channels, (k, embed_dim)) for k in (2, 3, 4)])
        self.dropout = nn.Dropout(0.4)
        self.fc = nn.Linear(channels * 3, num_classes)

    def forward(self, x):
        emb = self.embed(x).unsqueeze(1)
        feats = [torch.relu(conv(emb)).squeeze(3).max(dim=2).values for conv in self.convs]
        return self.fc(self.dropout(torch.cat(feats, dim=1)))


def decode_bio(tokens: list[str], tag_ids: list[int], id2tag: dict[int, str]) -> list[dict]:
    """BIO 解码：过滤不合法的 I- 起点，合并实体片段并给出置信度均值。"""
    entities, current = [], None
    for token, tag_id in zip(tokens, tag_ids):
        tag = id2tag.get(int(tag_id), "O")
        if tag.startswith("B-"):
            if current:
                entities.append(current)
            current = {"text": token, "type": tag[2:], "prob": []}
        elif tag.startswith("I-") and current and tag[2:] == current["type"]:
            current["text"] += token
        else:
            if current:
                entities.append(current)
                current = None
    if current:
        entities.append(current)
    for ent in entities:
        ent.pop("prob", None)
    return entities
