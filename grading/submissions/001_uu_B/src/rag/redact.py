"""输入脱敏：手机号、身份证、邮箱在进入检索与 LLM 前脱敏，日志同样不落原文。"""
from __future__ import annotations

import re

PATTERNS = [
    ("phone", re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")),
    ("id_card", re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)")),
    ("email", re.compile(r"([A-Za-z0-9._%+-]{1,2})[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")),
]


def redact(text: str) -> tuple[str, int]:
    """返回脱敏文本与命中数量；只替换中间段，保留可读性。"""
    count = 0
    for _, pattern in PATTERNS:
        def _sub(m):
            nonlocal count
            count += 1
            return m.group(1) + "*" * max(2, len(m.group(0)) - len(m.group(1)) - len(m.group(2))) + m.group(2)
        text = pattern.sub(_sub, text)
    return text, count
