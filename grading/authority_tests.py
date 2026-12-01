"""权威来源隔离、审核和采集安全回归；不调用真实数据库或外部网站。"""
import sys,argparse,json,tempfile,types,hashlib
from pathlib import Path
from contextlib import ExitStack
from unittest import TestCase,main
from unittest.mock import patch
args=argparse.ArgumentParser();args.add_argument("scheme",choices=["A","B"])
parsed=args.parse_args()
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/("medqa-kg" if parsed.scheme=="A" else "medqa-rag")
sys.path.insert(0,str(BASE))
import kb.authority as module

class Collection:
    def __init__(self): self.rows=[]
    def find_one(self,query):
        return next((dict(row) for row in self.rows if all(row.get(k)==v for k,v in query.items())),None)
    def update_one(self,query,change,upsert=False):
        row=next((row for row in self.rows if all(row.get(k)==v for k,v in query.items())),None)
        if row is None:
            if not upsert:return
            row=dict(query);row.update(change.get("$setOnInsert",{}));self.rows.append(row)
        row.update(change.get("$set",{}))
    def count_documents(self,query):
        return sum(all(row.get(k)==v for k,v in query.items()) for row in self.rows)
class DB:
    def __init__(self):self.kb_pending=Collection();self.kb_sync_completed=Collection()

def seed():
    return {"id":"who-demo","url":"https://www.who.int/zh/news-room/fact-sheets/detail/asthma",
      "title":"哮喘","entity":"哮喘","publisher":"WHO","published_at":"2026-04-28","aliases":[],
      "facts":{"symptom":{"text":"课程症状摘要","values":["咳嗽"],"anchors":["哮喘","咳嗽"]}}}
class AuthorityTests(TestCase):
    def test_url_allowlist_and_credential_rejection(self):
        for url in ("http://www.who.int/demo","https://www.who.int.evil/demo",
                    "https://u:p@www.who.int/demo","https://127.0.0.1/demo","https://www.who.int:8443/demo"):
            with self.subTest(url=url),self.assertRaises(ValueError):module.validate_url(url)

    def test_missing_evidence_anchor_blocks_source(self):
        response=types.SimpleNamespace(is_redirect=False,headers={"Content-Type":"text/html"},
            raise_for_status=lambda:None,iter_content=lambda size:[b"<h1>Unrelated page</h1>"])
        context=types.SimpleNamespace(__enter__=lambda self:response,__exit__=lambda *a:None)
        from unittest.mock import MagicMock
        manager=MagicMock();manager.__enter__.return_value=response
        with tempfile.TemporaryDirectory() as directory,patch.object(module,"AUTHORITY_DIR",Path(directory)),patch.object(module.requests,"get",return_value=manager):
            with self.assertRaises(ValueError):module.fetch(seed())
            self.assertFalse(list(Path(directory).rglob("*.html")))

    def test_chunks_have_factual_scope_and_provenance(self):
        item={"name":"哮喘","aliases":[],"source_id":"who-demo","doc_id":"d"*32,"source":"WHO",
              "publisher":"WHO","url":seed()["url"],"published_at":"2026-04-28","retrieved_at":"today",
              "source_hash":"f"*64,"review_status":"source_checked","clinical_review":"not_performed",
              "facts":seed()["facts"]}
        first=module.chunks([item]);second=module.chunks([item])
        self.assertEqual(first,second)
        self.assertEqual(first[0]["kb_scope"],"authoritative")
        self.assertIn("咳嗽",first[0]["entities"])
        self.assertTrue(all(key in first[0] for key in ("url","source_hash","source","section","doc_id")))

    def test_review_required_blocks_then_approval_publishes_once(self):
        self.exercise_review(True)
    def test_review_switch_can_disable_pending(self):
        self.exercise_review(False)
    def exercise_review(self,review):
        db=DB()
        with tempfile.TemporaryDirectory() as directory,ExitStack() as stack:
            path=Path(directory);inbox=path/"inbox";inbox.mkdir()
            catalog=path/"sources.json";catalog.write_text('{"sources":[]}',encoding="utf-8")
            (inbox/"demo.source.json").write_text(json.dumps(seed(),ensure_ascii=False),encoding="utf-8")
            for name,value in (("AUTHORITY_DIR",path),("AUTHORITY_SEEDS",catalog)):
                stack.enter_context(patch.object(module,name,value))
            stack.enter_context(patch("config.INBOX_DIR",inbox))
            stack.enter_context(patch("config.KB_REQUIRE_REVIEW",review))
            stack.enter_context(patch.object(module,"_database",return_value=db))
            fetch=stack.enter_context(patch.object(module,"fetch",return_value="f"*64))
            stack.enter_context(patch.object(module,"ingest",return_value={"documents":1,"chunks":1,"embedded":1,"elapsed_ms":2}))
            first=module.sync("test")
            if review:
                self.assertEqual(first["pending"],1);self.assertEqual(first["registered"],0)
                fetch.assert_not_called()
                doc=db.kb_pending.rows[0]["doc_id"]
                db.kb_pending.update_one({"doc_id":doc},{"$set":{"status":"approved"}})
                second=module.sync("review")
                self.assertEqual(second["registered"],1)
            else:self.assertEqual(first["registered"],1)
            final=module.sync("repeat")
            self.assertEqual(final["registered"],0);self.assertEqual(final["skipped"],1)
            self.assertEqual(fetch.call_count,1)

    def test_empty_or_invalid_fact_anchors_rejected(self):
        bad=seed();bad["facts"]["symptom"]["anchors"]=[]
        with self.assertRaises(ValueError):module.validate_seed(bad)

if parsed.scheme=="A":
    class GraphScopeTests(TestCase):
        def test_missing_category_does_not_fabricate_cycle(self):
            with patch.object(module,"records",return_value=[]):
                rows,query,params=module.query_graph(types.SimpleNamespace(backend="neo4j"),"ask_cycle","未知疾病")
            self.assertEqual(rows,[]);self.assertEqual(query,"")
else:
    class RetrievalScopeTests(TestCase):
        def test_fallback_keeps_source_scope(self):
            import rag.pipeline as pipeline
            calls=[]
            def query(**kwargs):
                calls.append(kwargs["query_filter"])
                return types.SimpleNamespace(points=[])
            obj=pipeline.RAGPipeline.__new__(pipeline.RAGPipeline)
            obj.client=types.SimpleNamespace(query_points=query)
            with patch.object(pipeline,"KB_USE_AUTHORITY",True):obj.search([0.0]*1024,["错误实体"])
            self.assertEqual(len(calls),2)
            for query_filter in calls:
                self.assertTrue({"kb_scope","review_status"}<={part.key for part in query_filter.must})
            self.assertNotIn("entities",{part.key for part in calls[-1].must})


if parsed.scheme=="B":
    class GroundingTests(TestCase):
        def test_missing_character_in_drug_name_rejected(self):
            from rag.generate import cited_spans_supported
            contexts=[{"text":"资料列举氢氯噻嗪等药物。"}]
            self.assertTrue(cited_spans_supported("资料列举氢氯噻嗪等药物[1]。",contexts))
            self.assertFalse(cited_spans_supported("资料列举氢噻嗪等药物[1]。",contexts))
        def test_negation_and_decimal_dose_not_changed(self):
            from rag.generate import cited_spans_supported
            contexts=[{"text":"不可自行用药。示例剂量1.5 mg。"}]
            self.assertFalse(cited_spans_supported("可自行用药[1]。",contexts))
            self.assertFalse(cited_spans_supported("示例剂量15 mg[1]。",contexts))
        def test_valid_fact_with_wrong_reference_rejected(self):
            from rag.generate import cited_spans_supported
            self.assertFalse(cited_spans_supported("血压需测量[2]。",[{"text":"血压需测量。"},{"text":"无关资料。"}]))

if __name__=="__main__": main(argv=[sys.argv[0]],verbosity=2)
