"""在线 LLM 生成：OpenAI 兼容 /chat/completions，严格引用编号；不可用时抽取式兜底。"""
from __future__ import annotations

import logging
import re

import httpx

from config import EXTRACTIVE_FALLBACK, LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_TEMPERATURE, LLM_TIMEOUT

logger = logging.getLogger("rag_generate")

SYSTEM = (
    "你是严谨的医药知识问答助手。只能依据给定的【资料】回答，禁止补充资料之外的诊断、剂量或疗效。"
    "每个结论后必须标注来源编号，如[1][2]，编号必须来自资料。资料不足时明确说“知识库暂未收录”。"
    "回答用中文，简洁分点，最后提醒“仅供参考，不能替代医生诊断与处方”。"
)


def _prompt(question: str, contexts: list[dict]) -> list[dict]:
    blocks = []
    for i, c in enumerate(contexts, 1):
        blocks.append(f"[{i}] 标题：{c.get('title', '')}｜段落：{c.get('section', '')}｜来源：{c.get('source', '')}\n{c.get('text', '')}")
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"【资料】\n" + "\n\n".join(blocks) + f"\n\n【问题】{question}"},
    ]


def sanitize_citations(answer: str, max_ref: int) -> tuple[str, int]:
    """删除越界引用编号，返回清洗后文本与被删除数量。"""
    removed = 0

    def _sub(m):
        nonlocal removed
        nums = [int(x) for x in re.findall(r"\d+", m.group(0))]
        keep = [n for n in nums if 1 <= n <= max_ref]
        removed += len(nums) - len(keep)
        return "".join(f"[{n}]" for n in keep)

    cleaned = re.sub(r"(?:\[\d+\])+", _sub, answer)
    return cleaned, removed


def call_llm(question: str, contexts: list[dict]) -> str:
    if not LLM_API_KEY:
        raise RuntimeError("LLM_API_KEY 未配置")
    payload = {
        "model": LLM_MODEL,
        "messages": _prompt(question, contexts),
        "temperature": LLM_TEMPERATURE,
        "max_tokens": 700,
    }
    headers = {"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"}
    with httpx.Client(timeout=LLM_TIMEOUT) as client:
        resp = client.post(f"{LLM_BASE_URL.rstrip('/')}/chat/completions", json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    return (data["choices"][0]["message"]["content"] or "").strip()


def extractive(question: str, contexts: list[dict]) -> str:
    """无 LLM 时的兜底：只拼接检索片段并标注编号，不生成新事实。"""
    lines = ["根据知识库检索到的资料："]
    for i, c in enumerate(contexts[:3], 1):
        text = re.sub(r"\s+", " ", c.get("text", "")).strip()
        lines.append(f"{i}. {text} [{i}]")
    lines.append("以上内容为知识库原文摘录，仅供参考，不能替代医生诊断与处方。")
    return "\n".join(lines)


def generate(question: str, contexts: list[dict]) -> tuple[str, str, int, str]:
    """返回 (答案, 模式, 越界引用删除数, 错误信息)。"""
    try:
        answer = call_llm(question, contexts)
        answer, removed = sanitize_citations(answer, len(contexts))
        if not re.search(r"\[\d+\]", answer):
            raise ValueError("生成结果缺少有效引用")
        return answer, "llm", removed, ""
    except Exception as exc:
        logger.warning("llm failed: %s", exc)
        if EXTRACTIVE_FALLBACK and contexts:
            answer = extractive(question, contexts)
            return answer, "extractive", 0, str(exc)
        return "", "none", 0, str(exc)
