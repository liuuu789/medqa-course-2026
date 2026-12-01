"""隔离回归：不连接真实数据库，不调用在线 LLM，不改已有业务数据。"""
import argparse
import contextlib
import importlib
import io
import json
import logging
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

parser=argparse.ArgumentParser()
parser.add_argument("scheme",choices=["A","B"])
args=parser.parse_args()
root=Path(__file__).resolve().parents[1]
project=root/("medqa-kg" if args.scheme=="A" else "medqa-rag")
sys.path.insert(0,str(project))

class Common(unittest.TestCase):
    def test_clean_semantics(self):
        from clean import clean_text,normalize_list
        for text in ("无发热","未见异常","饭后每日1次","禁用；孕妇慎用","0.5 mg","10 mL"):
            self.assertIn(text,clean_text("<p>"+text+"</p>"))
        self.assertEqual(normalize_list(["发热","","发热",None]),["发热"])

    def test_scanner_jsonl_and_redacted_report(self):
        from backup.sensitive import scan_tree
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)
            phone="139"+"1234"+"5678"
            (path/"records.jsonl").write_text(json.dumps({"text":phone}),encoding="utf-8")
            hits=scan_tree(path)
            self.assertTrue(any(hit["type"]=="phone" for hit in hits))
            self.assertNotIn(phone,str(hits))

    def test_scan_key_identity_private_key(self):
        from backup.sensitive import scan_tree
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)
            (path/"text.txt").write_text("sk-"+"a"*24+"\n"+"110101"+"19900101"+"123X"+"\n"+"-----BEGIN "+"PRIVATE KEY-----",encoding="utf-8")
            self.assertEqual({x["type"] for x in scan_tree(path)},{"api_key","id_card","private_key"})

    def test_backup_blocks_dry_run_and_push(self):
        import backup.backup as backup
        for dry_run in (True,False):
            with self.subTest(dry_run=dry_run),tempfile.TemporaryDirectory() as directory:
                base=Path(directory); (base/"packages").mkdir()
                (base/"raw.jsonl").write_text("139"+"1234"+"5678",encoding="utf-8")
                with contextlib.ExitStack() as stack:
                    for name,value in {"BASE_DIR":base,"BACKUP_DIR":base/"packages","RAW_CORPUS":base/"raw.jsonl",
                          "CLEAN_CORPUS":base/"missing","QUESTION_BANK":base/"missing",
                          "REPORT_FILE":base/"report.txt","STATUS_FILE":base/"status.json",
                          "INCLUDE":[],"BACKUP_REPO":""}.items():
                        stack.enter_context(patch.object(backup,name,value))
                    if args.scheme=="B":
                        stack.enter_context(patch.object(backup,"CHUNKS_FILE",base/"missing"))
                    result=backup.run_backup("regression",dry_run=dry_run)
                    self.assertEqual(result["status"],"blocked")
                    self.assertFalse(list((base/"packages").glob("*.tar.gz")))

    def test_backup_clean_package_excludes_weights_and_env(self):
        import backup.backup as backup
        import tarfile
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory); (base/"packages").mkdir()
            (base/"models").mkdir()
            (base/"models/secret.pt").write_bytes(b"weight")
            (base/".env").write_text("SECRET=hidden",encoding="utf-8")
            (base/"hello.py").write_text("print('demo')",encoding="utf-8")
            with contextlib.ExitStack() as stack:
                for name,value in {"BASE_DIR":base,"BACKUP_DIR":base/"packages","RAW_CORPUS":base/"missing",
                    "CLEAN_CORPUS":base/"missing","QUESTION_BANK":base/"missing","REPORT_FILE":base/"report.txt",
                    "STATUS_FILE":base/"status.json","INCLUDE":["models",".env","hello.py"],"BACKUP_REPO":""}.items():
                    stack.enter_context(patch.object(backup,name,value))
                if args.scheme=="B": stack.enter_context(patch.object(backup,"CHUNKS_FILE",base/"missing"))
                result=backup.run_backup("regression",dry_run=True)
                self.assertEqual(result["status"],"ok")
                with tarfile.open(base/"packages"/result["last_file"]) as tar:
                    names=tar.getnames()
                self.assertIn("hello.py",names)
                self.assertFalse(any("secret.pt" in n or n==".env" for n in names))

    def test_watcher_detects_content_change(self):
        import kb.watcher as watcher
        with tempfile.TemporaryDirectory() as directory,patch.object(watcher,"INBOX_DIR",Path(directory)):
            obj=watcher.InboxWatcher(lambda source:{})
            first=obj.fingerprint()
            (Path(directory)/"demo.html").write_text("one",encoding="utf-8")
            second=obj.fingerprint()
            (Path(directory)/"demo.html").write_text("two",encoding="utf-8")
            third=obj.fingerprint()
            self.assertNotEqual(first,second); self.assertNotEqual(second,third)

if args.scheme=="A":
    class SchemeA(unittest.TestCase):
        def test_segmentation(self):
            from segment import segment
            self.assertEqual(segment("感冒药物治疗"),["感冒","药物","治疗"])

        def test_risk_does_not_query_or_run_models(self):
            from qa_service import QAEngine
            obj=QAEngine.__new__(QAEngine)
            obj.backend=types.SimpleNamespace(backend="neo4j")
            from config import DICT_PATH
            obj._dict_stamp=DICT_PATH.stat().st_mtime_ns
            obj.preprocess=lambda value:value
            obj.recognize=lambda value: self.fail("高风险不应执行NER")
            result=obj.answer("孕妇高血压吃什么药")
            self.assertEqual(result["status"],"safety")
            self.assertEqual(result["evidence"]["rows"],[])
            self.assertNotIn("药品：",result["answer"])
            self.assertEqual(result["timings"]["model_ms"],0)
else:
    class SchemeB(unittest.TestCase):
        def test_citation_coverage(self):
            from rag.generate import citations_cover_claims
            for text in ("有发热[1]。","有发热。[1]","有发热[1]。有咳嗽[2]。"):
                self.assertTrue(citations_cover_claims(text,2),text)
            for text in ("","有发热。","有发热[3]。","有发热[1]。可以自行服药。"):
                self.assertFalse(citations_cover_claims(text,2),text)

        def test_invalid_generation_is_api_error(self):
            import rag.generate as generate
            with patch.object(generate,"call_llm",return_value="有发热[1]。未引用的结论。"):
                answer,mode,removed,error=generate.generate("问题",[{"text":"资料"}])
            self.assertTrue(error); self.assertNotEqual(mode,"llm")

        def test_network_error_never_becomes_ok(self):
            from rag.pipeline import RAGPipeline
            import rag.pipeline as pipeline
            obj=RAGPipeline.__new__(RAGPipeline); obj.dict={}; obj.names=[]
            obj.search=lambda *a:([{"text":"资料","score":0.9,"source":"教学","section":"概述","doc_id":"demo"}],True)
            with patch.object(pipeline,"KB_USE_AUTHORITY",False),patch.object(pipeline,"embed_query",return_value=[0.0]*1024),patch.object(pipeline,"generate",return_value=("","none",0,"TimeoutException")):
                result=obj.answer("感冒有哪些表现")
            self.assertEqual(result["status"],"api_error")
            self.assertIn("不能替代医生",result["answer"])

        def test_redaction(self):
            from rag.redact import redact
            raw="139"+"1234"+"5678"+"，证件："+"110101"+"19900101"+"123X"
            text,count=redact(raw)
            self.assertEqual(count,2)
            self.assertNotIn("13912345678",text)
            self.assertNotIn("11010119900101123X",text)

        def test_all_early_statuses_have_advice(self):
            from rag.pipeline import RAGPipeline
            obj=RAGPipeline.__new__(RAGPipeline); obj.dict={}; obj.names=[]
            for question,status in (("这个药怎么吃","clarify"),("孕妇胸痛怎么办","safety"),("火星人感冒吃什么药","empty")):
                result=obj.answer(question)
                self.assertEqual(result["status"],status)
                self.assertIn("不能替代医生",result["answer"])

        def test_log_does_not_record_question(self):
            from rag.pipeline import RAGPipeline
            obj=RAGPipeline.__new__(RAGPipeline); obj.dict={}; obj.names=[]
            stream=io.StringIO(); handler=logging.StreamHandler(stream)
            logger=logging.getLogger("rag_pipeline"); logger.addHandler(handler)
            try: obj.answer("孕妇胸痛测试唯一标识XYZ")
            finally: logger.removeHandler(handler)
            self.assertNotIn("测试唯一标识XYZ",stream.getvalue())


class FakeCollection:
    def __init__(self):
        self.docs=[]
    def matches(self,doc,query):
        return all((doc.get(k)!=v["$ne"] if isinstance(v,dict) and "$ne" in v else doc.get(k)==v)
                   for k,v in query.items())
    def create_index(self,*args,**kwargs): pass
    def find_one(self,query,projection=None):
        return next((dict(d) for d in self.docs if self.matches(d,query)),None)
    def find(self,query,projection=None):
        return [dict(d) for d in self.docs if self.matches(d,query)]
    def update_one(self,query,update,upsert=False):
        doc=next((d for d in self.docs if self.matches(d,query)),None)
        created=doc is None
        if created and not upsert:
            return types.SimpleNamespace(matched_count=0,upserted_id=None)
        if created:
            doc=dict(query); self.docs.append(doc); doc.update(update.get("$setOnInsert",{}))
        doc.update(update.get("$set",{}))
        return types.SimpleNamespace(matched_count=int(not created),upserted_id="new" if created else None)
    def update_many(self,query,update):
        for doc in self.docs:
            if self.matches(doc,query): doc.update(update.get("$set",{}))
    def count_documents(self,query):
        return len(self.find(query))
    def delete_many(self,query):
        self.docs[:]=[d for d in self.docs if not self.matches(d,query)]

class FakeDB:
    def __init__(self): self.collections={}
    def __getattr__(self,name): return self.collections.setdefault(name,FakeCollection())

class NoRetention:
    def __init__(self,*args): pass
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def save(self,*args): pass

class SyncContracts(unittest.TestCase):
    def test_review_then_publish_and_repeat_is_idempotent(self):
        module=importlib.import_module("kb.auto_add" if args.scheme=="A" else "kb.sync")
        db=FakeDB()
        with tempfile.TemporaryDirectory() as directory,contextlib.ExitStack() as stack:
            base=Path(directory)
            html="<h1 class='name'>回归演示疾病</h1><div class='desc'>演示资料</div><div class='section'>概述</div><ul class='drug'><li>演示药物</li></ul>"
            (base/"sample.html").write_text(html,encoding="utf-8")
            for name,value in {"INBOX_DIR":base,"KB_REQUIRE_REVIEW":True,"Retention":NoRetention}.items():
                stack.enter_context(patch.object(module,name,value))
            stack.enter_context(patch("config.KB_USE_AUTHORITY",False))
            publish=stack.enter_context(patch("kb.publish.publish",return_value={}))
            if args.scheme=="A":
                stack.enter_context(patch.object(module,"STATS_FILE",base/"stats.json"))
                stack.enter_context(patch.object(module,"get_mongo",return_value=db))
                stack.enter_context(patch.object(module,"load_bank",return_value=[]))
                index=stack.enter_context(patch.object(module,"_add_to_graph",return_value=1))
            else:
                stack.enter_context(patch.object(module,"STATS",base/"stats.json"))
                stack.enter_context(patch.object(module,"mongo",return_value=db))
                stack.enter_context(patch.object(module,"ensure_collection"))
                stack.enter_context(patch("rag.embed.probe",return_value={"dim":1024,"model":"qwen3-embedding:0.6b"}))
                stack.enter_context(patch.object(module,"embed_documents",side_effect=lambda texts:[[0.1]*1024 for _ in texts]))
                vector=types.SimpleNamespace(upsert=unittest.mock.Mock(),delete=unittest.mock.Mock())
                stack.enter_context(patch.object(module,"qdrant",return_value=vector))
                index=vector.upsert
            first=module.sync_once("test")
            self.assertEqual(first["failed"],0)
            index.assert_not_called(); publish.assert_not_called()
            self.assertEqual(db.kb_pending.count_documents({"status":"pending"}),1)
            pending=db.kb_pending.docs[0]
            db.kb_pending.update_one({"doc_id":pending["doc_id"]},{"$set":{"status":"approved"}})
            second=module.sync_once("review")
            self.assertEqual(second["failed"],0)
            self.assertEqual(index.call_count,1); self.assertEqual(publish.call_count,1)
            third=module.sync_once("repeat")
            self.assertEqual(third.get("added",third.get("added_chunks")),0)
            self.assertEqual(third["skipped"],1)
            self.assertEqual(index.call_count,1)
            self.assertIn("elapsed_ms",third); self.assertEqual(third["scanned"],1)

    def test_watcher_retries_failure_then_stops(self):
        import kb.watcher as watcher
        import threading,time
        calls=[]
        def callback(trigger):
            calls.append(trigger)
            return {"failed":1 if len(calls)==1 else 0}
        with tempfile.TemporaryDirectory() as directory,patch.object(watcher,"INBOX_DIR",Path(directory)),patch.object(watcher,"KB_WATCH_INTERVAL_SEC",0.02):
            obj=watcher.InboxWatcher(callback); obj.start()
            deadline=time.monotonic()+1
            while len(calls)<2 and time.monotonic()<deadline: time.sleep(0.01)
            obj.stop()
            self.assertGreaterEqual(len(calls),2)
            self.assertFalse(obj.thread.is_alive())


class NewContracts(unittest.TestCase):
    def test_hash_not_misclassified_as_phone_but_text_still_scanned(self):
        from backup.sensitive import scan_tree
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory); phone="139"+"1234"+"5678"
            value="a"*10+phone+"b"*11
            for suffix in (".json", ".jsonl"):
                file=base/("records"+suffix)
                file.write_text(json.dumps({"doc_id":value,"source_doc":value},indent=2) if suffix==".json"
                                else json.dumps({"doc_id":value,"source_doc":value}),encoding="utf-8")
                self.assertEqual(scan_tree(base),[])
                file.write_text(json.dumps({"doc_id":value,"text":phone}),encoding="utf-8")
                self.assertTrue(scan_tree(base))
                file.unlink()

if args.scheme=="A":
    class TrainingContracts(unittest.TestCase):
        def test_augmented_groups_never_cross_validation(self):
            from train import augmented_bank,grouped_split
            bank=[{"question":"样例"+str(i),"intent":"ask_check"} for i in range(30)]
            rows=augmented_bank(bank)
            train,validation=grouped_split(rows)
            self.assertTrue(validation)
            self.assertFalse({r["group"] for r in train}&{r["group"] for r in validation})
else:
    class EmbeddingContracts(unittest.TestCase):
        def test_parallel_batches_keep_payload_order(self):
            import rag.embed as embed
            import time
            def batch(texts):
                time.sleep(0.02 if texts[0]=="0" else 0)
                return [[float(value)] for value in texts]
            with patch.object(embed,"EMBED_BATCH",2),patch.object(embed,"EMBED_CONCURRENCY",3),patch.object(embed,"embed_batch",side_effect=batch):
                self.assertEqual(embed.embed_documents([str(i) for i in range(7)]),[[float(i)] for i in range(7)])

        def test_dimension_mismatch_rejected(self):
            import rag.embed as embed
            response=types.SimpleNamespace(raise_for_status=lambda:None,json=lambda:{"embeddings":[[1.0,2.0]]})
            client=types.SimpleNamespace(post=lambda *a,**k:response)
            with patch.object(embed,"embed_client",return_value=client),patch.object(embed.time,"sleep"):
                with self.assertRaises(RuntimeError): embed.embed_batch(["demo"],retries=1)

        def test_low_score_entity_filter_falls_back_and_sorts(self):
            from rag.pipeline import RAGPipeline
            obj=RAGPipeline.__new__(RAGPipeline)
            def query(**kwargs):
                points=[types.SimpleNamespace(id="low"+str(i),score=0.1,payload={}) for i in range(3)]
                if kwargs["query_filter"] is None or not any(getattr(c,"key",None)=="entities" for c in kwargs["query_filter"].must):
                    points=[types.SimpleNamespace(id="high",score=0.9,payload={})]
                return types.SimpleNamespace(points=points)
            obj.client=types.SimpleNamespace(query_points=query)
            rows,filtered=obj.search([0.0]*1024,["演示错误实体"])
            self.assertEqual(rows[0]["score"],0.9); self.assertFalse(filtered)


if args.scheme=="B":
    class DeepSeekContracts(unittest.TestCase):
        def test_request_uses_configured_thinking_and_model(self):
            import rag.generate as generate
            client=unittest.mock.MagicMock()
            response=unittest.mock.MagicMock()
            response.json.return_value={"choices":[{"message":{"content":"演示资料[1]。"}}]}
            client.__enter__.return_value=client; client.post.return_value=response
            with patch.object(generate,"LLM_API_KEY","dummy-local-test"),patch.object(generate,"LLM_THINKING","disabled"),patch.object(generate.httpx,"Client",return_value=client):
                self.assertEqual(generate.call_llm("演示问题",[{"text":"演示资料"}]),"演示资料[1]。")
            payload=client.post.call_args.kwargs["json"]
            self.assertEqual(payload["thinking"],{"type":"disabled"})
            self.assertEqual(payload["model"],generate.LLM_MODEL)

        def test_key_only_setup_preserves_other_configuration(self):
            import configure_llm as setup
            from dotenv import dotenv_values
            with tempfile.TemporaryDirectory() as directory,patch.object(setup,"BASE_DIR",Path(directory)),patch.object(sys,"argv",["configure_llm.py","--key-only"]),patch.object(setup.getpass,"getpass",return_value="dummy-local-test"):
                target=Path(directory)/".env"; target.write_text("OTHER_OPTION=keep\n",encoding="utf-8")
                with contextlib.redirect_stdout(io.StringIO()) as stream:
                    self.assertEqual(setup.main(),0)
                values=dotenv_values(target)
                self.assertEqual(values["OTHER_OPTION"],"keep")
                self.assertEqual(values["LLM_API_KEY"],"dummy-local-test")
                self.assertNotIn("dummy-local-test",stream.getvalue())


class DeliveryContracts(unittest.TestCase):
    def test_dry_run_never_touches_git_or_placeholder_repository(self):
        import backup.publish as delivery
        with patch.object(delivery,"BACKUP_REPO","git@github.com:<user>/<private-repo>.git"),patch.object(delivery.subprocess,"run") as run:
            result=delivery.publish_package(Path("unused.tar.gz"),True)
        self.assertEqual(result["state"],"dry_run"); run.assert_not_called()

suite=unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
result=unittest.TextTestRunner(verbosity=2).run(suite)
raise SystemExit(not result.wasSuccessful())
