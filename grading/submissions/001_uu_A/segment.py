"""中文分词：前向 + 后向最大匹配，启发式选择更贴合医学文本的切分。"""
from __future__ import annotations

import json
from pathlib import Path

from config import DICT_PATH


CORE_WORDS = {
    "感冒", "药物", "治疗", "疾病", "症状", "检查", "预防", "药品", "诊断", "患者", "医生",
    "发热", "咳嗽", "头痛", "腹泻", "呕吐", "高血压", "糖尿病", "肺炎", "胃炎", "贫血",
}


def load_words(dict_path: Path | None = None) -> set[str]:
    path = dict_path or DICT_PATH
    words = set(CORE_WORDS)
    if Path(path).exists():
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        words |= set(data.keys())
    return words


def forward_match(sentence: str, words: set[str], max_len: int) -> list[str]:
    """最大前向匹配：从左向右，窗口从最长词长递减尝试。"""
    result, i = [], 0
    while i < len(sentence):
        matched = None
        for size in range(min(max_len, len(sentence) - i), 0, -1):
            piece = sentence[i:i + size]
            if piece in words:
                matched = piece
                break
        if matched:
            result.append(matched)
            i += len(matched)
        else:
            result.append(sentence[i])
            i += 1
    return result


def backward_match(sentence: str, words: set[str], max_len: int) -> list[str]:
    """最大后向匹配：从右向左扫描，结果再反转。"""
    result, i = [], len(sentence)
    while i > 0:
        matched = None
        for size in range(min(max_len, i), 0, -1):
            piece = sentence[i - size:i]
            if piece in words:
                matched = piece
                break
        if matched:
            result.append(matched)
            i -= len(matched)
        else:
            result.append(sentence[i - 1])
            i -= 1
    return list(reversed(result))


def _single_char_count(tokens: list[str]) -> int:
    return sum(1 for t in tokens if len(t) == 1)


def choose(fwd: list[str], bwd: list[str]) -> list[str]:
    """启发式：词数更少优先 → 单字词更少优先 → 保持前向结果。"""
    if len(fwd) != len(bwd):
        return fwd if len(fwd) < len(bwd) else bwd
    return fwd if _single_char_count(fwd) <= _single_char_count(bwd) else bwd


def segment(sentence: str, words: set[str] | None = None, max_len: int | None = None) -> list[str]:
    words = words if words is not None else load_words()
    if not words:
        return list(sentence)
    if max_len is None:
        max_len = max(len(w) for w in words)
    sentence = "".join(str(sentence).split())
    if not sentence:
        return []
    return choose(forward_match(sentence, words, max_len), backward_match(sentence, words, max_len))


if __name__ == "__main__":
    print(segment("感冒药物治疗"))
