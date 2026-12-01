"""方案 B 验收：数据量、切块、五段耗时、引用、状态机、检索证据、运维接口。"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
API = "http://localhost:8001"
results: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


def get(path):
    with urllib.request.urlopen(API + path, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def post(path, payload):
    req = urllib.request.Request(API + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def count(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def main() -> int:
    from retention import audit
    from rag.store import mongo

    try:
        retained = audit(mongo())
        check("MongoDB 来源及清洗历史 > 10000", retained["passed"], json.dumps(retained))
    except Exception as exc:
        check("MongoDB 来源及清洗历史 > 10000", False, type(exc).__name__)
    raw = count(BASE / "data" / "corpus" / "raw_docs.jsonl")
    clean = count(BASE / "data" / "corpus" / "clean_docs.jsonl")
    chunks = count(BASE / "data" / "corpus" / "chunks.jsonl")
    check("原始语料 >= 10000 且永久保留", raw >= 10000, f"{raw} 条")
    check("清洗语料 >= 10000 且永久保留", clean >= 10000, f"{clean} 条")
    check("切块 >= 10000", chunks >= 10000, f"{chunks} 条")
    check("实体词典存在", (BASE / "resource" / "dict" / "entity_dict.json").exists())
    check("题库存在", (BASE / "data" / "corpus" / "question_bank.json").exists())
    check("PWA manifest/图标", (BASE / "web" / "manifest.json").exists() and (BASE / "web" / "icon.png").exists())
    check("Docker Compose 存在", (BASE / "docker-compose.yml").exists())

    try:
        h = get("/health")
        check("GET /health", h.get("status") in ("up", "degraded"), json.dumps(h, ensure_ascii=False)[:180])
        check("Qdrant 向量点 >= 10000", (h.get("points") or 0) >= 10000, str(h.get("points")))
        check("Ollama 在线", bool(h.get("ollama")), str(h.get("ollama")))
    except Exception as exc:
        check("GET /health", False, str(exc))

    try:
        clarify = post("/ask", {"question": "这个药怎么吃"})
        check("歧义 clarfy", clarify.get("status") == "clarify", clarify.get("status", ""))
        safety = post("/ask", {"question": "孕妇胸痛呼吸困难怎么办"})
        check("高风险 safety", safety.get("status") == "safety", safety.get("status", ""))
        empty = post("/ask", {"question": "火星人感冒吃什么药"})
        check("知识缺失 empty", empty.get("status") == "empty", empty.get("status", ""))
        normal = post("/ask", {"question": "2型糖尿病常用什么药"})
        check("正常问答 status=ok（无 LLM Key 时允许 api_error）",
              normal.get("status") in ("ok", "api_error"), normal.get("status", ""))
        check("五段耗时齐全", all(k in normal.get("timings", {}) for k in
                                  ("preprocess_ms", "embed_ms", "search_ms", "llm_ms", "total_ms")))
        check("检索证据带来源与分数", bool(normal.get("evidence")) and all(
            "score" in e and "doc_id" in e for e in normal.get("evidence", [])))
        if normal.get("status") == "ok":
            check("答案含引用编号", normal.get("citations", 0) > 0, str(normal.get("citations")))
            check("生成模式为 llm 或 extractive", normal.get("mode") in ("llm", "extractive"), normal.get("mode"))
        else:
            check("无 Key 时标注 api_error 并保留证据",
                  bool(normal.get("evidence")) and bool(normal.get("error")), str(normal.get("error"))[:60])
    except Exception as exc:
        check("问答链路", False, str(exc))

    try:
        check("KB 统计接口", "runs" in get("/admin/kb/stats"))
        check("入库状态接口", "store" in get("/admin/ingest/status"))
    except Exception as exc:
        check("运维接口", False, str(exc))

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} PASS")
    report = BASE / "evidence" / "verify-report.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(f"{'PASS' if ok else 'FAIL'}\t{name}\t{detail}" for name, ok, detail in results)
                      + f"\n\n{passed}/{len(results)} PASS\n", encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
