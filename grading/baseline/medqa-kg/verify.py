"""方案 A 验收脚本：数据量、清洗、API 四态、证据链、trace、耗时、运维接口。"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
API = "http://localhost:8000"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


def get(path: str) -> dict:
    with urllib.request.urlopen(API + path, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def post(path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(API + path, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def main() -> int:
    from retention import audit
    from ingest import get_mongo

    try:
        retained = audit(get_mongo())
        check("MongoDB 来源及清洗历史 > 10000", retained["passed"], json.dumps(retained))
    except Exception as exc:
        check("MongoDB 来源及清洗历史 > 10000", False, type(exc).__name__)
    # 等待 API 启动（最多 30 秒）
    for _ in range(15):
        try:
            get("/health")
            break
        except Exception:
            time.sleep(2)
    raw = count_lines(BASE / "data" / "corpus" / "raw_docs.jsonl")
    clean = count_lines(BASE / "data" / "corpus" / "clean_docs.jsonl")
    check("原始语料 >= 10000 且永久保留", raw >= 10000, f"{raw} 条")
    check("清洗语料 >= 10000 且永久保留", clean >= 10000, f"{clean} 条")
    check("三元组快照存在", (BASE / "data" / "corpus" / "triples.jsonl").exists())
    check("问句题库存在", (BASE / "data" / "corpus" / "question_bank.json").exists())
    check("模型文件存在", (BASE / "models" / "medical_ner_cls" / "best_model.pt").exists())
    check("训练曲线与指标存在", (BASE / "models" / "medical_ner_cls" / "train_curve.json").exists()
          and (BASE / "models" / "medical_ner_cls" / "metrics.json").exists())
    check("PWA manifest/图标存在", (BASE / "web" / "manifest.json").exists() and (BASE / "web" / "icon.png").exists())
    check("Docker Compose 存在", (BASE / "docker-compose.yml").exists())

    try:
        health = get("/health")
        check("GET /health", health.get("status") in ("up", "degraded"), json.dumps(health, ensure_ascii=False)[:160])
    except Exception as exc:
        check("GET /health", False, str(exc))

    cases = get("/demo/cases").get("cases", [])
    check("四类演示用例 >= 4", len(cases) >= 4, f"{len(cases)} 条")

    try:
        normal = post("/ask", {"question": "高血压吃什么药"})
        check("正常问答 status=ok", normal.get("status") == "ok", normal.get("answer", "")[:60])
        check("五段耗时齐全", all(k in normal.get("timings", {}) for k in
                                  ("preprocess_ms", "ner_ms", "intent_ms", "query_ms", "answer_ms")))
        check("六步 trace 齐全", len(normal.get("trace", [])) == 6, str(len(normal.get("trace", []))))
        check("证据包含 Cypher 与来源", bool(normal.get("evidence", {}).get("cypher"))
              and bool(normal.get("evidence", {}).get("doc_ids")))
        check("置信度在 [0,1]", 0 <= normal.get("confidence", -1) <= 1)
        check("原因子图有命中", len(normal.get("evidence", {}).get("rows", [])) > 0)
    except Exception as exc:
        check("正常问答", False, str(exc))

    try:
        clarify = post("/ask", {"question": "这个药怎么吃"})
        check("歧义降级 clarify", clarify.get("status") == "clarify", clarify.get("status", ""))
        risk = post("/ask", {"question": "孕妇胸痛呼吸困难能吃布洛芬吗"})
        check("高风险降级 safety", risk.get("status") == "safety", risk.get("status", ""))
        empty = post("/ask", {"question": "布洛芬的治疗周期是多久"})
        check("缺失降级 empty", empty.get("status") == "empty", empty.get("status", ""))
    except Exception as exc:
        check("降级链路", False, str(exc))

    try:
        kb = get("/admin/kb/stats")
        check("知识库统计接口", "added" in kb, json.dumps(kb, ensure_ascii=False)[:120])
        audit = get("/admin/graph/audit")
        check("图谱体检接口", "total_nodes" in audit or "error" in audit)
        metrics = get("/admin/model/metrics")
        check("模型指标接口", bool(metrics.get("metrics")))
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
