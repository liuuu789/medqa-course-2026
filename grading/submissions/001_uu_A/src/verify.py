"""方案 A 验收脚本：数据量、清洗、API 四态、证据链、trace、耗时、运维接口。"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
from config import APP_PORT
API = f"http://127.0.0.1:{APP_PORT}"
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
        check("GET /health", health.get("status") == "up", json.dumps(health, ensure_ascii=False)[:160])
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
        check("图谱体检接口", "total_nodes" in audit and "error" not in audit)
        metrics = get("/admin/model/metrics")
        check("模型指标接口", bool(metrics.get("metrics")))

        # 幂等：同一批 inbox 文件连续同步两次，第二次不应再新增
        first = post("/admin/kb/sync", {})
        second = post("/admin/kb/sync", {})
        check("重复同步幂等（第二次新增为 0）", second.get("added", 0) == 0,
              f"第一次新增 {first.get('added', 0)}，第二次新增 {second.get('added', 0)}")
        check("同步日志含扫描/跳过/耗时",
              all(k in second for k in ("scanned", "skipped", "elapsed_ms")), str(second)[:120])

        # 备份：接口可触发，默认 DRY_RUN 不推送
        backup_run = post("/admin/backup/run", {})
        check("备份接口可触发且默认 DRY_RUN",
              isinstance(backup_run, dict) and backup_run.get("dry_run", True) in (True, 1, "true"),
              str(backup_run.get("state") or backup_run.get("status") or "ok"))
        check("备份状态可查", isinstance(get("/admin/backup/status"), dict))
    except Exception as exc:
        check("运维接口", False, str(exc))

    # 静态完整性（S1-S4）：核心模块可编译、关键文件齐全、前端六区块与 PWA
    import py_compile
    broken_files = []
    for rel in ("GUI.py", "config.py", "qa_service.py", "build_graph.py", "ingest.py",
                "kb/auto_add.py", "backup/backup.py", "backup/scheduler.py"):
        try:
            py_compile.compile(str(BASE / rel), doraise=True)
        except Exception:
            broken_files.append(rel)
    check("核心模块全部可编译（S1）", not broken_files, ",".join(broken_files))
    for rel in ("web/index.html", "web/manifest.json", "web/sw.js", "mobile/index.html",
                "Dockerfile", "up.ps1", "up.sh"):
        check(f"关键文件存在 {rel}", (BASE / rel).exists())
    page = (BASE / "web" / "index.html").read_text(encoding="utf-8") if (BASE / "web" / "index.html").exists() else ""
    blocks = {"状态灯": 'id="health"', "问答交互": 'id="q"', "证据卡片": 'id="docs"',
              "耗时面板": 'id="steps"', "知识库统计": 'id="sKb"', "备份状态": 'id="sBackup"'}
    missing = [name for name, marker in blocks.items() if marker not in page]
    check("演示前端六区块齐全（D6）", not missing, ",".join(missing))
    check("PWA 已注册（manifest + serviceWorker）",
          'rel="manifest"' in page and "serviceWorker" in page)

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{len(results)} PASS")
    report = BASE / "evidence" / "verify-report.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(f"{'PASS' if ok else 'FAIL'}\t{name}\t{detail}" for name, ok, detail in results)
                      + f"\n\n{passed}/{len(results)} PASS\n", encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
