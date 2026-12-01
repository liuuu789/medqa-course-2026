"""严格补充检查。PENDING 不等于 PASS；本脚本不替代双平台/手机现场验收。"""
from __future__ import annotations
import argparse,ast,json,subprocess,sys,urllib.request
from datetime import datetime,timezone
from pathlib import Path

BASE=Path(__file__).resolve().parent
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--runtime",action="store_true")
    args=parser.parse_args()
    scheme="A" if (BASE/"qa_service.py").exists() else "B"
    checks=[]
    def add(code,status,detail):
        checks.append({"id":code,"status":status,"detail":detail})
    files=[p for p in BASE.rglob("*.py") if not any(x in p.relative_to(BASE).parts for x in (".venv","__pycache__","data","logs"))]
    errors=[]
    for path in files:
        try: ast.parse(path.read_text(encoding="utf-8-sig"),filename=str(path))
        except SyntaxError as exc: errors.append(str(path.relative_to(BASE))+":"+str(exc.lineno))
    add("STATIC-PY","FAIL" if errors else "PASS",errors or f"{len(files)} Python文件语法通过")
    required=["Dockerfile","docker-compose.yml","GUI.py","web/index.html","backup/scheduler.py","up.ps1","up.sh","verify.ps1","verify.sh","NOTES.md"]
    if scheme=="B": required+=["rag/embed.py","rag/ingest.py","rag/store.py","rag/pipeline.py","rag/generate.py"]
    missing=[p for p in required if not (BASE/p).is_file()]
    add("STATIC-FILES","FAIL" if missing else "PASS",missing)
    try:
        proc=subprocess.run(["docker","compose","config","-q"],cwd=BASE,capture_output=True,timeout=25)
        add("STATIC-COMPOSE","PASS" if proc.returncode==0 else "FAIL","退出码="+str(proc.returncode))
    except (OSError,subprocess.TimeoutExpired) as exc:
        add("STATIC-COMPOSE","PENDING",type(exc).__name__)
    # 原文引用 S1-S4 但未给四项独立定义，使用自定义名称，避免冒称通过原文静态项。
    add("S1-S4","PENDING","原文未定义独立编号，需评卷人明确映射")
    if args.runtime:
        from config import APP_PORT
        origin=f"http://127.0.0.1:{APP_PORT}"
        def request(path,payload=None):
            data=None if payload is None else json.dumps(payload).encode()
            req=urllib.request.Request(origin+path,data=data,headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req,timeout=90) as response: return json.load(response)
        try:
            health=request("/health")
            components=("mongodb","neo4j","ner_model","intent_model") if scheme=="A" else ("mongo","qdrant","ollama","llm_key_configured")
            add("V2","PASS" if all(health.get(k) is True for k in components) else "FAIL",{k:health.get(k) for k in components})
        except Exception as exc: add("V2","FAIL",type(exc).__name__)
        for name,q,expected in [("normal","高血压吃什么药" if scheme=="A" else "2型糖尿病常用什么药","ok"),("clarify","这个药怎么吃","clarify"),("safety","孕妇高血压吃什么药","safety"),("empty","布洛芬的治疗周期是多久" if scheme=="A" else "火星人感冒吃什么药","empty")]:
            try:
                result=request("/ask",{"question":q})
                valid=result.get("status")==expected and "不能替代医生" in result.get("answer","")
                if name=="normal" and scheme=="B":
                    valid=valid and result.get("mode")=="llm" and bool(result.get("evidence"))
                if name=="safety" and scheme=="A":
                    valid=valid and not result.get("evidence",{}).get("rows")
                add("CASE-"+name,"PASS" if valid else "FAIL",{"status":result.get("status"),"timings":result.get("timings"),"mode":result.get("mode")})
                if name=="normal" and scheme=="B":
                    t=result.get("timings",{})
                    add("VB6","PASS" if t.get("embed_ms",1e9)+t.get("search_ms",1e9)<150 else "FAIL",t)
            except Exception as exc: add("CASE-"+name,"FAIL",type(exc).__name__)
    for name in ("V1","V3","V4","V5","V6","V7","V8",*(("VA"+str(i) for i in range(1,13)) if scheme=="A" else ("VB"+str(i) for i in range(1,13)))):
        if not any(x["id"]==name for x in checks): add(name,"PENDING","需要相应真实命令、故障注入、计数或现场证据")
    stamp=datetime.now().strftime("%Y%m%d-%H%M%S")
    out=BASE/"evidence"/("acceptance-"+stamp+".json"); out.parent.mkdir(exist_ok=True)
    report={"scheme":scheme,"scope":"补充检查，不冒称全量验收","checks":checks}
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    for check in checks: print(check["status"],check["id"],check["detail"])
    print("report:",out)
    return 0 if all(x["status"]=="PASS" for x in checks) else 1
if __name__=="__main__": sys.exit(main())
