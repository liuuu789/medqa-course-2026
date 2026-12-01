"""直接评估模型预测，不用词典命中置信度替代实体级F1。"""
from __future__ import annotations
import argparse,json
from pathlib import Path
import torch
from config import BASE_DIR, EVIDENCE_DIR, INTENT_MAX_LEN, MAX_SEQ_LEN, MODEL_PATH, INTENT_MODEL_PATH
from qa_service import QAEngine
from segment import load_words,segment

def spans(tags):
    found=set(); start=None; label=None
    for index,tag in enumerate([*tags,"O"]):
        prefix,_,current=tag.partition("-")
        if start is not None and (prefix!="I" or current!=label):
            found.add((start,index,label)); start=label=None
        if prefix=="B" or (prefix=="I" and start is None):
            start,label=index,current
    return found

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--dataset",type=Path,default=BASE_DIR/"docs/model_challenge.jsonl")
    args=parser.parse_args()
    data=[json.loads(line) for line in args.dataset.read_text(encoding="utf-8").splitlines() if line.strip()]
    obj=QAEngine.__new__(QAEngine)
    ner,vocab,labels=obj._load_ner()
    intent,words,intent_labels=obj._load_intent()
    if ner is None or intent is None: raise RuntimeError("需先训练并保存两套模型")
    tp=pred_count=gold_count=correct=0; details=[]
    dictionary=load_words()
    with torch.inference_mode():
        for row in data:
            text=row["text"][:MAX_SEQ_LEN]
            ids=[vocab.get(char,vocab.get("<unk>",1)) for char in text]
            logits=ner(torch.tensor([ids+[0]*(MAX_SEQ_LEN-len(ids))]))
            predicted=spans([labels[int(index)] for index in logits.argmax(-1)[0][:len(text)]])
            gold={(e["start"],e["end"],e["label"]) for e in row["entities"] if e["end"]<=len(text)}
            tp+=len(predicted&gold); pred_count+=len(predicted); gold_count+=len(gold)
            tokens=segment(row["text"],dictionary)[:INTENT_MAX_LEN]
            ids=[words.get(token,words.get("<unk>",1)) for token in tokens]
            got=intent_labels[int(intent(torch.tensor([ids+[0]*(INTENT_MAX_LEN-len(ids))])).argmax(-1)[0])]
            correct+=int(got==row["intent"])
            details.append({"text":row["text"],"gold_spans":sorted(gold),"pred_spans":sorted(predicted),
                            "expected_intent":row["intent"],"predicted_intent":got})
    precision=tp/max(1,pred_count); recall=tp/max(1,gold_count)
    report={"model_path":str(MODEL_PATH),"intent_model_path":str(INTENT_MODEL_PATH),"dataset":str(args.dataset),"samples":len(data),"metric":"exact_entity_span_micro_f1",
            "precision":precision,"recall":recall,"ner_f1":2*precision*recall/max(1e-12,precision+recall),
            "intent_accuracy":correct/max(1,len(data)),"note":"小型手写问句与词典预标注挑战集，标签需人工复核；不覆盖临床泛化，禁止覆盖训练metrics",
            "details":details}
    target=EVIDENCE_DIR/"model-challenge.json"
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k!="details"},ensure_ascii=False))
    return 0
if __name__=="__main__": raise SystemExit(main())
