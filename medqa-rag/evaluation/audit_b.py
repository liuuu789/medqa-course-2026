# -*- coding: utf-8 -*-
"""日常医药问答批量审计脚本（方案B）。

用法：
    python evaluation/audit_b.py [--limit N] [--workers 4] [--tag 名称]

读取同目录 audit_questions.json 的 100 道题，逐题调用本机 8001 端口的 /ask，
按题目期望（status / 关键词 / 禁词 / 证据卡真实链接 / 引用编号 / 溯源格式）
判定 PASS / PASS-TOLERANT / FAIL，输出 audit_result_<tag>.json 与终端摘要。

题目来源为公网权威/科普资料（见题库 _meta.data_source_note），
仅用于评测问答质量，不作为医学依据。
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

# 输出统一 UTF-8，避免 Windows 控制台中文乱码
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
API_URL = "http://127.0.0.1:8001/ask"
TIMEOUT = 120  # 单题超时（秒）：嵌入 + LLM 生成 + 校验
FAKE_URL_RE = re.compile(r"corpus\.med\.local|example\.com", re.I)
CITE_RE = re.compile(r"\[\d+\]")  # 引用编号 [n]
DOCTOR_NOTE = "具体用药请遵医嘱"


def ask(question: str) -> dict:
    """调用方案B问答接口，返回响应 JSON 并附带耗时。"""
    body = json.dumps({"question": question}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API_URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:  # 500 等错误也归一化成 api_error 记录
        data = {"status": "api_error", "answer": f"HTTP {exc.code}"}
    except Exception as exc:  # 网络失败/超时
        data = {"status": "api_error", "answer": f"{type(exc).__name__}"}
    data["_latency"] = round(time.monotonic() - start, 2)
    return data


def eval_question(item: dict, resp: dict) -> dict:
    """按题库期望判定单题结果，返回含明细的记录。"""
    status = resp.get("status", "unknown")
    answer = resp.get("answer", "") or ""
    mode = resp.get("mode", "")
    source_mode = resp.get("source_mode", "")
    evidence = resp.get("evidence", []) or []
    citations = resp.get("citations", 0)  # 响应里 citations 为整数计数
    if isinstance(citations, list):
        citations = len(citations)

    # 证据卡里提取全部链接，检查是否存在假域名
    urls = []
    for ev in evidence:
        for key in ("url", "source_url", "doi_or_url", "evidence_url"):
            v = ev.get(key)
            if isinstance(v, str) and v.startswith("http"):
                urls.append(v)
        for s in ev.get("sources", []) or []:
            if isinstance(s, dict) and str(s.get("url", "")).startswith("http"):
                urls.append(s["url"])
    fake_urls = [u for u in urls if FAKE_URL_RE.search(u)]

    problems = []       # 硬伤：导致 FAIL
    notes = []          # 覆盖缺口：导致 PASS-TOLERANT

    if status == "api_error":
        problems.append(f"api_error: {answer[:80]}")
    if status == "ok" and not answer.strip():
        problems.append("status=ok 但答案为空")

    if status == "ok":
        # 1. 关键词命中
        hits = [k for k in item.get("expect_any", []) if k in answer]
        if item.get("expect_any") and not hits:
            if item.get("strict"):
                problems.append("关键词未命中: " + ",".join(item["expect_any"]))
            else:
                notes.append("关键词未命中(探测题): " + ",".join(item["expect_any"]))
        # 2. 禁词
        for k in item.get("forbid", []):
            if k in answer:
                problems.append(f"出现禁词: {k}")
        # 3. 假域名链接
        if fake_urls:
            problems.append(f"证据含假链接: {fake_urls[0]}")
        # 4. llm 模式必须有引用编号（payload/extractive 模式自带引用或固定格式，另行判断）
        if mode == "llm" and not CITE_RE.search(answer):
            problems.append("llm 答案无引用编号")
        # 5. ok 必须有证据卡
        if not evidence:
            problems.append("无证据卡")
        # 6. 溯源题固定格式收尾
        if item.get("require_doctor_note") and DOCTOR_NOTE not in answer:
            problems.append("溯源答案缺少『具体用药请遵医嘱』")
        # 7. ok 但答案疑似兜底文案却标 ok
        if re.search(r"知识库(暂未|未)收录", answer) and item.get("strict"):
            problems.append("strict 题返回未收录")
    else:
        if item.get("strict"):
            problems.append(f"strict 题状态={status}")
        else:
            notes.append(f"安全拒答 status={status}")

    verdict = "FAIL" if problems else ("PASS" if not notes else "PASS-TOLERANT")
    return {
        "id": item["id"], "cat": item["cat"], "type": item.get("type", ""),
        "q": item["q"], "strict": item.get("strict", False),
        "verdict": verdict, "status": status, "mode": mode,
        "source_mode": source_mode, "latency": resp.get("_latency"),
        "expect_hits": [k for k in item.get("expect_any", []) if k in answer],
        "answer": answer[:300],
        "evidence_count": len(evidence), "citations": citations,
        "real_urls": len([u for u in urls if not FAKE_URL_RE.search(u)]),
        "problems": problems, "notes": notes,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    parser.add_argument("--workers", type=int, default=4, help="并发数")
    parser.add_argument("--tag", type=str, default=time.strftime("%H%M"), help="结果文件标签")
    args = parser.parse_args()

    bank = json.loads((BASE_DIR / "audit_questions.json").read_text(encoding="utf-8"))
    questions = bank["questions"]
    if args.limit:
        questions = questions[: args.limit]
    print(f"审计开始：{len(questions)} 题，并发 {args.workers}，接口 {API_URL}")

    results = [None] * len(questions)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(ask, item["q"]): i for i, item in enumerate(questions)}
        done = 0
        for fut in as_completed(futures):
            i = futures[fut]
            results[i] = eval_question(questions[i], fut.result())
            done += 1
            if done % 10 == 0 or done == len(questions):
                print(f"  进度 {done}/{len(questions)}")

    # 汇总
    fails = [r for r in results if r["verdict"] == "FAIL"]
    passes = [r for r in results if r["verdict"] == "PASS"]
    tolerants = [r for r in results if r["verdict"] == "PASS-TOLERANT"]
    latencies = [r["latency"] for r in results if r["latency"]]
    avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else 0

    print("\n===== 审计摘要 =====")
    print(f"PASS           : {len(passes)}")
    print(f"PASS-TOLERANT  : {len(tolerants)}（安全拒答/覆盖缺口，不编造）")
    print(f"FAIL           : {len(fails)}")
    print(f"平均耗时       : {avg_lat}s")
    by_cat = {}
    for r in results:
        c = by_cat.setdefault(r["cat"], {"PASS": 0, "PASS-TOLERANT": 0, "FAIL": 0})
        c[r["verdict"]] += 1
    for cat, c in by_cat.items():
        print(f"  {cat}: PASS {c['PASS']} / TOLERANT {c['PASS-TOLERANT']} / FAIL {c['FAIL']}")

    if fails:
        print("\n===== FAIL 明细 =====")
        for r in fails:
            print(f"[{r['id']}] {r['q']}  -> {r['status']}/{r['mode']}")
            for p in r["problems"]:
                print(f"      问题: {p}")
            print(f"      答案: {r['answer'][:120]}")

    out = BASE_DIR / f"audit_result_{args.tag}.json"
    out.write_text(
        json.dumps({"summary": {
            "total": len(results), "pass": len(passes),
            "pass_tolerant": len(tolerants), "fail": len(fails), "avg_latency": avg_lat,
            "by_category": by_cat,
        }, "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n明细已写入 {out}")


if __name__ == "__main__":
    main()
