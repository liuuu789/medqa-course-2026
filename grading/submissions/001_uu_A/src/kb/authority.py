"""权威来源登记、抓取留存和版本化事实；不在问答时实时抓网页。"""
from __future__ import annotations
import argparse,hashlib,json,time,uuid
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urlsplit,urljoin
import requests
from bs4 import BeautifulSoup
from config import AUTHORITY_DIR, AUTHORITY_SEEDS, AUTHORITY_STATE, AUTHORITY_HOSTS, AUTHORITY_TIMEOUT, DICT_PATH

FIELDS={"desc":"概述","symptom":"症状","drug":"药物资料","check":"检查","prevent":"预防"}
RELATIONS={"symptom":("HAS_SYMPTOM","Symptom"),"drug":("HAS_DRUG","Drug"),
           "check":("NEED_CHECK","Check"),"prevent":("PREVENTS","Prevent")}
INTENT_FIELD={"ask_drug":"drug","ask_symptom":"symptom","ask_check":"check","ask_prevent":"prevent",
              "ask_plan":"drug"}

def atomic_json(path,body):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    temporary.write_text(json.dumps(body,ensure_ascii=False,indent=2),encoding="utf-8")
    temporary.replace(path)

def seeds():
    return json.loads(AUTHORITY_SEEDS.read_text(encoding="utf-8"))["sources"]

def records():
    if not AUTHORITY_STATE.exists(): return []
    return json.loads(AUTHORITY_STATE.read_text(encoding="utf-8")).get("records",[])

def validate_url(url):
    parsed=urlsplit(url)
    if (parsed.scheme!="https" or parsed.hostname not in AUTHORITY_HOSTS or parsed.username
            or parsed.password or parsed.port not in (None,443)):
        raise ValueError("来源必须是登记的HTTPS权威站点")
    return url

def fetch(seed):
    url=validate_url(seed["url"])
    for attempt in range(4):
        with requests.get(url,headers={"User-Agent":"MedQA-Course/1.0 (source verification)"},
                          timeout=AUTHORITY_TIMEOUT,allow_redirects=False,stream=True) as response:
            if response.is_redirect:
                url=validate_url(urljoin(url,response.headers["Location"])); continue
            response.raise_for_status()
            if "html" not in response.headers.get("Content-Type","").lower():
                raise ValueError("来源不是HTML，需使用相应专用适配器")
            content=bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content)>2_000_000: raise ValueError("来源超过2MB限制")
            html=bytes(content).decode("utf-8-sig")
            text=BeautifulSoup(html,"html.parser").get_text(" ",strip=True)
            if seed["title"] not in text: raise ValueError("来源标题不符")
            for fact in seed["facts"].values():
                if not all(anchor in text for anchor in fact["anchors"]):
                    raise ValueError("来源内容变化，需要重新核对事实摘编")
            digest=hashlib.sha256(content).hexdigest()
            target=AUTHORITY_DIR/"raw"/(seed["id"]+"-"+digest+".html")
            target.parent.mkdir(parents=True,exist_ok=True)
            if not target.exists(): target.write_bytes(content)
            return digest
    raise ValueError("来源重定向次数过多")

def prepare(refresh=False):
    prior={row["source_id"]:row for row in records()}
    result=[]
    for seed in seeds():
        old=prior.get(seed["id"])
        canonical=json.dumps({"entity":seed["entity"],"facts":seed["facts"],"published":seed["published_at"]},
                             sort_keys=True,ensure_ascii=False)
        content_hash=hashlib.sha256(canonical.encode()).hexdigest()
        cache=AUTHORITY_DIR/"raw"/(seed["id"]+"-"+old["source_hash"]+".html") if old else None
        if old and not refresh and cache and cache.exists() and old["content_hash"]==content_hash and hashlib.sha256(cache.read_bytes()).hexdigest()==old["source_hash"]:
            result.append(old); continue
        source_hash=fetch(seed)
        result.append({"source_id":seed["id"],"doc_id":hashlib.sha256((seed["id"]+content_hash).encode()).hexdigest()[:32],
            "name":seed["entity"],"aliases":seed["aliases"],"title":seed["title"],"url":seed["url"],
            "source":seed["publisher"],"publisher":seed["publisher"],"published_at":seed["published_at"],
            "retrieved_at":datetime.now(timezone.utc).isoformat(),"source_hash":source_hash,
            "content_hash":content_hash,"facts":seed["facts"],"review_status":"source_checked",
            "reviewed_by":"assistant_source_alignment","clinical_review":"not_performed",
            "license_reference":seed.get("license_reference","https://www.who.int/about/policies/publishing/copyright" if "who.int" in urlsplit(seed["url"]).hostname else seed["url"])})
    return result

def chunks(items):
    output=[]
    for item in items:
        for field,fact in item["facts"].items():
            text=item["name"]+"｜"+FIELDS[field]+"｜"+fact["text"]
            digest=hashlib.sha256((item["doc_id"]+field+text).encode()).hexdigest()
            output.append({key:value for key,value in item.items() if key not in ("facts","aliases")} | {
                "chunk_id":digest[:32],"content_hash":digest,"section":FIELDS[field],
                "text":text,"entities":[item["name"],*item["aliases"],*fact["values"]],
                "kb_scope":"authoritative"})
    return output

def publish(items,report):
    atomic_json(AUTHORITY_STATE,{"scope":"authoritative","records":items,"last_sync":report})
    dictionary=json.loads(DICT_PATH.read_text(encoding="utf-8")) if DICT_PATH.exists() else {}
    for item in items:
        for name in (item["name"],*item["aliases"]):
            dictionary[name]={"type":"Disease","cn":"疾病","source_id":item["source_id"]}
        for field,(_,label) in RELATIONS.items():
            for value in item["facts"].get(field,{}).get("values",[]):
                dictionary.setdefault(value,{"type":label,"cn":label,"source_id":item["source_id"]})
    atomic_json(DICT_PATH,dict(sorted(dictionary.items(),key=lambda pair:-len(pair[0]))))

def status():
    data=records()
    return {"mode":"authoritative","documents":len(data),"chunks":len(chunks(data)),
        "sources":[{k:item[k] for k in ("source_id","title","publisher","url","published_at","retrieved_at",
            "source_hash","review_status","reviewed_by","clinical_review")} for item in data],
        "clinical_review_completed":False}

def evidence_for(intent,name):
    field=INTENT_FIELD.get(intent)
    return [{k:item[k] for k in ("doc_id","source_id","source","title","url","published_at","retrieved_at",
                                "source_hash","review_status","reviewed_by","clinical_review")}
            | {"section":FIELDS[field]} for item in records()
            if field and field in item["facts"] and name in (item["name"],*item["aliases"])]

def evidence_for_drug(name):
    """药名为主语时，回溯它在哪些权威文档的事实摘编中被列名。"""
    output=[]
    for item in records():
        for field,fact in item["facts"].items():
            if name not in fact.get("values",[]): continue
            output.append({k:item[k] for k in ("doc_id","source_id","source","title","url","published_at","retrieved_at",
                                               "source_hash","review_status","reviewed_by","clinical_review")}
                          | {"section":FIELDS[field],"entity":item["name"],"fact":fact["text"]})
    return output

def query_drug_graph(backend,name):
    """按药名反查权威图谱中的疾病，用于“芬必得/氟西汀”这类以药为主语的问句。"""
    query=("MATCH (d:Disease)-[r:HAS_DRUG]->(n:Drug {name:$name}) "
           "WHERE r.kb_scope=$scope AND r.active=true "
           "RETURN DISTINCT d.name AS name ORDER BY name")
    params={"name":name,"scope":"authoritative"}
    if backend.backend=="neo4j":
        with backend.driver.session() as session:
            rows=[row["name"] for row in session.run(query,**params)]
    else:
        rows=sorted({item["name"] for item in records()
                     if name in item["facts"].get("drug",{}).get("values",[])})
    return rows,query,params

def _ingest_impl(refresh=False):
    from neo4j import GraphDatabase
    from config import NEO4J_URI,NEO4J_USER,NEO4J_PASSWORD
    from ingest import get_mongo
    start=time.perf_counter(); items=prepare(refresh); db=get_mongo()
    driver=GraphDatabase.driver(NEO4J_URI,auth=(NEO4J_USER,NEO4J_PASSWORD),connection_timeout=5)
    before=0; after=0
    with driver.session() as session:
        before=session.run("MATCH ()-[r]->() WHERE r.kb_scope=$scope RETURN count(r) AS c",scope="authoritative").single()["c"]
        for item in items:
            def transaction(tx):
                tx.run("MATCH ()-[r]->() WHERE r.kb_scope=$scope AND r.source_id=$source "
                       "SET r.active=false",scope="authoritative",source=item["source_id"]).consume()
                for field,(relation,label) in RELATIONS.items():
                    for value in item["facts"].get(field,{}).get("values",[]):
                        tx.run(f"MERGE (d:Disease {{name:$name}}) MERGE (n:{label} {{name:$value}}) "
                               f"MERGE (d)-[r:{relation} {{kb_scope:$scope,source_doc:$doc}}]->(n) "
                               "SET r.source_id=$source,r.source_url=$url,r.source_hash=$hash,r.active=true",
                               name=item["name"],value=value,scope="authoritative",doc=item["doc_id"],
                               source=item["source_id"],url=item["url"],hash=item["source_hash"]).consume()
            session.execute_write(transaction)
            db.authority_sources.update_one({"source_id":item["source_id"]},{"$set":item},upsert=True)
        after=session.run("MATCH ()-[r]->() WHERE r.kb_scope=$scope RETURN count(r) AS c",scope="authoritative").single()["c"]
    driver.close()
    report={"documents":len(items),"chunks":len(chunks(items)),"relations_before":before,
            "relations_after":after,"relation_delta":after-before,"elapsed_ms":round((time.perf_counter()-start)*1000,2)}
    publish(items,report)
    return report

def query_graph(backend,intent,name):
    field=INTENT_FIELD.get(intent)
    item=next((r for r in records() if name in (r["name"],*r["aliases"])),None)
    if not item or not field: return [],"",{}
    relation,label=RELATIONS[field]
    query=(f"MATCH (d:Disease {{name:$name}})-[r:{relation}]->(n:{label}) "
           "WHERE r.kb_scope=$scope AND r.active=true AND r.source_doc=$doc "
           "RETURN DISTINCT n.name AS name ORDER BY name")
    params={"name":item["name"],"scope":"authoritative","doc":item["doc_id"]}
    if backend.backend=="neo4j":
        with backend.driver.session() as session:
            rows=[row["name"] for row in session.run(query,**params)]
    else:
        rows=item["facts"].get(field,{}).get("values",[])
    return rows,query,params


from threading import Lock
_INGEST_LOCK=Lock()

def ingest(refresh=False):
    with _INGEST_LOCK:
        return _ingest_impl(refresh)

def validate_seed(seed):
    if not isinstance(seed,dict): raise ValueError("来源登记必须是对象")
    required=("id","url","title","entity","aliases","publisher","published_at","facts")
    if any(key not in seed for key in required): raise ValueError("来源登记字段缺失")
    import re
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}",seed["id"]): raise ValueError("来源id格式不符")
    validate_url(seed["url"])
    if not isinstance(seed["facts"],dict) or not seed["facts"]: raise ValueError("缺少事实摘编")
    if not isinstance(seed["aliases"],list) or any(not isinstance(v,str) for v in seed["aliases"]): raise ValueError("别名必须是字符串数组")
    for field,fact in seed["facts"].items():
        if field not in FIELDS or not isinstance(fact,dict): raise ValueError("未知事实字段")
        if not isinstance(fact.get("text"),str) or not fact["text"] or len(fact["text"])>1000: raise ValueError("摘编长度不符")
        if not isinstance(fact.get("values"),list) or any(not isinstance(v,str) or len(v)>128 for v in fact["values"]): raise ValueError("结构化值不符")
        if not isinstance(fact.get("anchors"),list) or not fact["anchors"] or any(not isinstance(v,str) or not v for v in fact["anchors"]):
            raise ValueError("核对锚点不能为空")
    return seed

def sync(trigger="manual"):
    from config import INBOX_DIR,KB_REQUIRE_REVIEW
    db=_database(); scanned=skipped=registered=0
    catalog=json.loads(AUTHORITY_SEEDS.read_text(encoding="utf-8"))
    by_id={item["id"]:item for item in catalog["sources"]}
    for path in sorted(INBOX_DIR.glob("*.source.json")):
        scanned+=1
        if path.stat().st_size>64000: raise ValueError("来源登记文件过大")
        candidate=validate_seed(json.loads(path.read_text(encoding="utf-8-sig")))
        digest=hashlib.sha256(json.dumps(candidate,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        if db.kb_sync_completed.find_one({"_id":digest,"kind":"authority_source"}):
            skipped+=1; continue
        db.kb_pending.update_one({"doc_id":digest},{"$setOnInsert":{
            "doc_id":digest,"kind":"authority_source","status":"pending" if KB_REQUIRE_REVIEW else "approved",
            "candidate":candidate,"created":datetime.now(timezone.utc).isoformat()}},upsert=True)
        pending=db.kb_pending.find_one({"doc_id":digest})
        if pending["status"]!="approved": continue
        # 来源检查成功后才能进入登记表；失败仍保留旧的已发布资料。
        fetch(candidate)
        by_id[candidate["id"]]=candidate
        catalog["sources"]=list(by_id.values())
        atomic_json(AUTHORITY_SEEDS,catalog)
        db.kb_sync_completed.update_one({"_id":digest},{"$set":{
            "kind":"authority_source","source_id":candidate["id"],"registered":True}},upsert=True)
        registered+=1
    report=ingest()
    stats_path=AUTHORITY_DIR/"sync-stats.json"
    previous=json.loads(stats_path.read_text(encoding="utf-8")) if stats_path.exists() else {}
    pending_count=db.kb_pending.count_documents({"kind":"authority_source","status":"pending"})
    current_added=report.get("embedded",report.get("relation_delta",0))
    stats={"runs":previous.get("runs",0)+1,"added":previous.get("added",0)+current_added,
           "skipped":previous.get("skipped",0)+skipped,"failed":0,"pending":pending_count,
           "last_trigger":trigger,"last_run":datetime.now(timezone.utc).isoformat(),
           "documents":report["documents"],"chunks":report["chunks"],"mode":"authoritative"}
    atomic_json(stats_path,stats)
    return {"trigger":trigger,"scanned":scanned,"registered":registered,"skipped":skipped,
            "added":current_added,"added_chunks":report.get("embedded",0),"pending":pending_count,
            "failed":0,"elapsed_ms":report["elapsed_ms"],"stats":stats,"authority":report}

def sync_stats():
    from config import INBOX_DIR
    path=AUTHORITY_DIR/"sync-stats.json"
    data=json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "runs":0,"added":0,"skipped":0,"failed":0,"pending":0,"mode":"authoritative"}
    data["registered_documents"]=len(records())
    data["inbox_files"]=len(list(INBOX_DIR.glob("*.source.json")))
    data["unregistered_html"]=len(list(INBOX_DIR.glob("*.html")))
    return data

def _database():
    from ingest import get_mongo
    return get_mongo()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--refresh",action="store_true")
    parser.add_argument("--status",action="store_true")
    args=parser.parse_args()
    print(json.dumps(status() if args.status else ingest(args.refresh),ensure_ascii=False,indent=2))
