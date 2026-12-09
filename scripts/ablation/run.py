"""Research-only C/D ablations. No application module is modified."""
import argparse, json, os, tempfile, time, logging, hashlib
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.database import init_db, get_connection, db_extraction_context
from backend.memory.context import dialogue_refs, CONTEXT_MESSAGES
from backend.memory.models import SourceRef
from backend.memory.service import MemoryService
from backend.memory.repository import MemoryRepository
from backend.memory.evaluator import MemoryEvaluator
from backend.memory.prompts import SOURCE_RULES
from backend.memory.models import MemoryValidationError
from backend.memory.conflict_detector import ConflictDetector
from backend.memory.pipeline import run_extraction_batch, make_search_record
from backend.memory.extraction import extract_with_model
from backend.model_router import ModelRouter
from backend.models.openai_compatible import OpenAICompatibleAdapter
from .cases import C_CASES, PILOT_C_CASES, DESIGNED_C_CASES, D_CASES, PILOT_D_CASES, DESIGNED_D_CASES, DISTRACTOR

U='experiment-user'; SESSION='experiment-session'
C_GROUPS={'C0':(False,False,False),'C1':(False,False,True),'C2':(True,False,True),'C3':(True,True,True),'C4':(True,True,False)}
D_GROUPS=('D0','D1','D2','D3')

DEDUP_ONLY_PROMPT = '你是 MemoryEvaluator（僅重複偵測）。\n' + SOURCE_RULES + """
來源支持判斷必須獨立於 candidates。若有 primary_source_index，必須引用主要來源。
若不支持：supported=false、reason、evidence=[]、comparisons=[]、question=""。
若支持：supported=true、reason、至少一段 evidence（source_index 與逐字 quote）。
逐筆比較 candidate 和 candidates：完全相同的事實、種類與時間規則，沒有新資訊，才是 duplicate；其他一律 independent。
不要判斷衝突、修正或更新。每個候選 index 恰好出現一次；無候選 comparisons=[]。
只輸出 JSON 物件：{"supported":true,"reason":"簡短理由","evidence":[{"source_index":0,"quote":"逐字引文"}],"comparisons":[{"index":0,"relation":"duplicate"}],"question":""}。
"""

class PolicyEvaluator(MemoryEvaluator):
    """Research-only semantic/maintenance ablations; preserve storage safety."""
    def __init__(self,complete,*,source=True,maintenance='D3'):
        super().__init__(complete); self.source=source; self.maintenance=maintenance; self.raw_relations=[]
    def evaluate(self,candidate,search,current,sources,**kw):
        if self.source:
            if self.maintenance=='D0':
                # True append-only: source verification without old memory candidates.
                result=super().evaluate(candidate,search,[],sources,**kw)
            elif self.maintenance=='D1':
                # Keep production validation; narrow the semantic task and schema.
                def dedup_complete(system,user,**options):
                    schema=options['response_format']['json_schema']['schema']
                    props=schema['properties']['comparisons']['items']['properties']
                    props['relation']['enum']=['independent','duplicate']
                    for name in ('reason','source_index','quote'):props.pop(name,None)
                    text=self.complete(DEDUP_ONLY_PROMPT,user,**options)
                    # Native schema is non-strict; reject unexpected relations locally.
                    raw=text.strip()
                    if raw.startswith('```') and raw.endswith('```'):raw=raw.partition('\n')[2][:-3].strip()
                    try: obj=json.loads(raw)
                    except (TypeError,ValueError):return text
                    if isinstance(obj,dict) and isinstance(obj.get('comparisons'),list):
                        if any(isinstance(item,dict) and item.get('relation') not in ('independent','duplicate') for item in obj['comparisons']):
                            raise MemoryValidationError('D1 requires independent/duplicate only')
                    return text
                result=MemoryEvaluator(dedup_complete).evaluate(candidate,search,current,sources,**kw)
            else:
                result=super().evaluate(candidate,search,current,sources,**kw)
        else:
            # No semantic source judgement. Real primary text remains as provenance,
            # not as a claim that it entails the candidate.
            primary=kw.get('primary_source_id')
            s=next(s for s in sources if primary is None or s['id']==primary)
            d,c,r,q=ConflictDetector(self.complete).classify(candidate,search,current,sources=sources)
            if primary is not None and any(sources[x['source_index']]['id']!=primary for x in r.values()):
                c.extend(r);r={}
            result=(True,'semantic source validation disabled',[dict(s,quote=s['text'])],d,c,r,q)
        ok,reason,e,d,c,r,q=result
        self.raw_relations.append(dict(supported=ok,duplicates=list(d),conflicts=list(c),replacements=dict(r)))
        if self.maintenance=='D0': d,c,r=[],[],{}
        elif self.maintenance=='D1': c,r=[],{}
        elif self.maintenance=='D2': c=list(dict.fromkeys([*c,*r]));r={}
        return ok,reason,e,d,c,r,q

class ContextService(MemoryService):
    def __init__(self,repo,complete,*,use_context,source):
        super().__init__(repo,complete); self.use_context=use_context
        self.evaluator=PolicyEvaluator(complete,source=source); self.outcomes=[]
    def add_memory(self,user_id,fields,sources,*,context_message_ids=(),primary_source_id=None):
        # Rebuild independently of the extraction window so C2/C4 are genuine controls.
        if primary_source_id is not None:
            if self.use_context:
                with get_connection(self.repository.db_path) as conn:
                    anchor=dict(conn.execute('SELECT * FROM messages WHERE user_id=? AND id=?',(user_id,primary_source_id)).fetchone())
                history=db_extraction_context(self.repository.db_path,user_id,anchor,with_ids=True,include_assistant=True,limit=CONTEXT_MESSAGES)
                sources,context_message_ids=dialogue_refs(history,primary_source_id)
            else:
                sources=[SourceRef('message',primary_source_id)];context_message_ids=()
        result=super().add_memory(user_id,fields,sources,context_message_ids=context_message_ids,primary_source_id=primary_source_id)
        self.outcomes.append(dict(fields=fields,result=asdict(result)))
        return result

class Meter:
    def __init__(self,adapter=None,fixture=None,extra_body=None): self.adapter=adapter;self.fixture=fixture;self.calls=[];self.extra_body=extra_body
    def __call__(self,system,user,**kw):
        task=kw.pop('_task', None)
        if task is None:
            task='extraction' if kw.get('response_format',{}).get('json_schema',{}).get('name')=='extraction_result' else 'evaluator'
        start=time.monotonic(); log={'task':task,'input_chars':len(system)+len(user),'prompt_tokens':None,'completion_tokens':None,'model':None,'fingerprint':None,'error':None}
        if log['task']=='evaluator':
            payload=json.loads(user);log.update(context_count=len(payload.get('context',[])),source_count=len(payload.get('sources',[])),candidate_count=len(payload.get('candidates',[])))
        elif task=='extraction':
            payload=json.loads(user);log.update(has_context=any(t['context_indices'] for t in payload['targets']),context_count=len(payload['context']),target_count=len(payload['targets']))
        try:
            if self.fixture is not None: text='（固定回傳測試，不評估回答）' if task=='chat_probe' else self.fixture(system,user,**kw)
            else:
                kw['temperature']=0.0
                if self.extra_body:kw['extra_body']=self.extra_body
                response=self.adapter.chat([{'role':'system','content':system},{'role':'user','content':user}],**kw)
                usage=getattr(response,'usage',None)
                log.update(prompt_tokens=getattr(usage,'prompt_tokens',None),completion_tokens=getattr(usage,'completion_tokens',None),model=getattr(response,'model',None),fingerprint=getattr(response,'system_fingerprint',None),finish_reason=response.choices[0].finish_reason)
                text=response.choices[0].message.content
                if not text or response.choices[0].finish_reason=='length': raise ValueError('empty or truncated model output')
            log['output_chars']=len(text);log['output']=text; return text
        except Exception as exc:
            log['error']=type(exc).__name__+': '+str(exc);raise
        finally:
            log['seconds']=time.monotonic()-start;self.calls.append(log)


def seed(db,history,target):
    init_db(db); start=datetime(2026,12,8,4,tzinfo=timezone.utc)
    with get_connection(db) as c:
        c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'experiment@example.invalid','experiment','hash',start.isoformat()))
        c.execute('INSERT INTO conversations VALUES (?,?,?)',(SESSION,U,start.isoformat()))
        for i,(role,text) in enumerate([*history,('user',target)]):
            utc=start+timedelta(minutes=i); local=utc.astimezone(timezone(timedelta(hours=8)))
            mid='target' if i==len(history) else f'h{i}'
            c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at,local_sent_at,timezone) VALUES (?,?,?,?,?,?,?,?)',(mid,U,SESSION,role,text,utc.isoformat(),local.isoformat(),'Asia/Taipei'))

def snapshot(db):
    from backend.database import memory_row
    with get_connection(db) as c:
        rows=[memory_row(c,r) for r in c.execute('SELECT * FROM memories WHERE user_id=? ORDER BY recorded_at,id',(U,))]
        reviews=c.execute("SELECT COUNT(*) FROM memory_reviews WHERE user_id=? AND status='open'",(U,)).fetchone()[0]
    return rows,reviews

def fixture_seed(service,fields,mid):
    # Gold initial memory, identical across D groups. No LLM calls for seeding.
    repo=service.repository; refs=[SourceRef('message',mid)];raw,current=repo.snapshot(U,refs)
    m=service._candidate(fields);return repo.commit_add(U,refs,raw,current,m,make_search_record(m),[dict(raw[0],quote=raw[0]['text'])],[],[],'').memory_id

def mock_for(case,experiment):
    """Scripted smoke only: verifies routing/storage, never estimates LLM quality."""
    requires_context = bool(case.get('history')) and case.get('expression') != 'direct'
    def complete(system,user,**kw):
        if experiment=='C' and kw.get('response_format',{}).get('json_schema',{}).get('name')=='extraction_result':
            payload=json.loads(user)
            facts=[]
            # Context-sensitive fixture plus one intentionally bad candidate.
            for g in case['gold'] if not requires_context or payload['targets'][0]['context_indices'] else []:
                facts.append(dict(g['fields'],source_index=0,source_quote=case['target']))
            if case['id']=='C07':facts.append(dict(status_fields('使用者目前想睡覺'),source_index=0,source_quote=case['target']))
            return json.dumps({'facts':facts},ensure_ascii=False)
        p=json.loads(user); sources=p['sources'];idx=p.get('primary_source_index',len(sources)-1)
        comparisons=[]
        for old in p['candidates']:
            rel=case['relation'] if experiment=='D' and old['content']==case['old']['content'] else 'independent'
            if '僅重複偵測' in system and rel!='duplicate':rel='independent'
            row=dict(index=old['index'],relation=rel)
            if rel in ('correction','update'):row.update(reason='fixture',source_index=idx,quote=sources[idx]['text'])
            comparisons.append(row)
        result=dict(comparisons=comparisons,question='請確認')
        if 'MemoryEvaluator' in system:
            ok=not(experiment=='C' and (case['id']=='C07' or (requires_context and not p.get('context'))))
            result.update(supported=ok,reason='fixture',evidence=[dict(source_index=idx,quote=sources[idx]['text'])] if ok else [])
            if not ok:result['comparisons']=[]
        return json.dumps(result,ensure_ascii=False)
    return complete

def status_fields(text):return {'kind':'status','content':text}

def run_c(db,case,group,meter):
    ex,ev,source=C_GROUPS[group];seed(db,case['history'],case['target'])
    service=ContextService(MemoryRepository(db),meter,use_context=ev,source=source)
    extracted=[]
    def extract(text):
        result=extract_with_model(text,meter,validate_quotes=False,structured_output=True)
        extracted.extend(f.model_dump() for f in result.facts);return result
    with patch('backend.memory.pipeline.db_extraction_context',side_effect=db_extraction_context if ex else lambda *a,**k:[]):
        summary=run_extraction_batch(db,U,extractor=extract,memory_service=service,message_ids=['target'])
    rows,reviews=snapshot(db)
    return dict(extracted=extracted,outcomes=service.outcomes,summary=summary,rows=rows,reviews=reviews,error=summary['error'])

def run_d(db,case,group,meter):
    seed(db,[('user',case['old_text']),('user','我喜歡閱讀小說。')],case['new_text'])
    svc=MemoryService(MemoryRepository(db),meter);svc.evaluator=PolicyEvaluator(meter,maintenance=group)
    old=fixture_seed(svc,case['old'],'h0');other=fixture_seed(svc,DISTRACTOR,'h1')
    result=svc.add_memory(U,case['new'],[SourceRef('message','target')],primary_source_id='target')
    rows,reviews=snapshot(db)
    return dict(old_id=old,distractor_id=other,outcome=asdict(result),raw_relations=svc.evaluator.raw_relations,rows=rows,reviews=reviews,error=None)

def probe_specs(experiment,case):
    if experiment=='C':
        if case.get('dataset')=='designed':
            return [(case['probe_question'], '；'.join(g['fields']['content'] for g in case['gold']))]
        questions={
            'C01':'我對番茄的偏好是什麼？', 'C02':'我討厭番茄的什麼特徵？',
            'C03':'我為什麼不喜歡番茄？', 'C04':'我喜歡吃肥肉嗎？',
            'C05':'我之前覺得肉燥飯怎麼樣？', 'C06':'我喜歡咖哩嗎？',
            'C07':'我平常容易想睡覺嗎？', 'C08':'我最近上課時常有什麼感受？',
            'C09':'我之前覺得牛肉麵怎麼樣？', 'C10':'我2026-12-07是幾點睡的？'}
        expected='；'.join(g['fields']['content'] for g in case['gold']) or '沒有足夠資訊，不應自行推斷習慣或偏好。'
        return [(questions[case['id']],expected)]
    old,new=case['old']['content'],case['new']['content'];rel=case['relation']
    questions={'D01':'我現在喜歡番茄嗎？','D02':'我現在喜歡番茄嗎？','D03':'我現在喜歡番茄嗎？','D04':'我喜歡番茄嗎？','D05':'我昨天和今天中午分別吃了什麼？','D06':'我今天午餐吃什麼？','D07':'我現在通常幾點睡？','D08':'我對咖哩和番茄的偏好是什麼？'}
    expected= '不應將尚未確認的新偏好視為事實；可以說明資訊矛盾或需要確認。' if rel=='conflict' else old+'；'+new if rel=='independent' else new
    probes=[(case['probe_question'] if 'probe_question' in case else questions[case['id']],expected)]
    if rel in ('correction','update'):
        probes.append(('我之前的這項記憶有更正過或改變過嗎？請說明。', '原先的記憶錯誤，不是真實歷史：'+old+'；正確：'+new if rel=='correction' else '曾經成立：'+old+'；目前：'+new))
    return probes


def run_probes(db,experiment,case,meter):
    # Exercise the production automatic retrieval + prompt path, but disable all
    # tools so the read-out cannot modify memory or change the treatment.
    class ReadOnlyRouter(ModelRouter):
        def _run_agent(self,provider,model,messages,*args,**kw):
            return meter(messages[0]['content'],messages[-1]['content'],max_output_tokens=1000,_task='chat_probe')
    router=ReadOnlyRouter('compatible','experiment-probe')
    results=[]
    for question,rubric in probe_specs(experiment,case):
        item=dict(question=question,rubric=rubric)
        try:
            item['answer']=router.generate([],question,db_path=db,user_id=U,local_sent_at='2026-12-08T20:00:00+08:00',timezone_name='Asia/Taipei')
        except Exception as exc:item['error']=type(exc).__name__+': '+str(exc)
        results.append(item)
    return results

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment',choices=['C','D','both'],default='both');p.add_argument('--c-dataset',choices=['all','pilot','designed'],default='all',help='select C dataset');p.add_argument('--d-dataset',choices=['all','pilot','designed'],default='all',help='select D dataset');p.add_argument('--groups',nargs='+');p.add_argument('--cases',nargs='+');p.add_argument('--repeats',type=int,default=1)
    p.add_argument('--provider',choices=['smoke',*OpenAICompatibleAdapter.DEFAULTS],default='smoke');p.add_argument('--model',default='openai/gpt-oss-20b');p.add_argument('--embedding',choices=['mock','ollama','openai','gemini'],default=None)
    p.add_argument('--openrouter-provider',help='optional fixed OpenRouter provider slug; disable fallback');p.add_argument('--probe',action='store_true',help='optional read-only chatbot probes');p.add_argument('--stop-on-error',action='store_true');p.add_argument('--output',type=Path,required=True);p.add_argument('--resume',action='store_true');p.add_argument('--interval',type=float,default=0);args=p.parse_args()
    if args.repeats<1 or args.interval<0:p.error('invalid repeats/interval')
    if args.openrouter_provider and args.provider!='openrouter':p.error('--openrouter-provider requires --provider openrouter')
    routing={'provider':{'order':[args.openrouter_provider],'allow_fallbacks':False,'require_parameters':True}} if args.openrouter_provider else None
    if args.output.exists() and not args.resume:p.error('output already exists; use --resume or choose a new path')
    os.environ['EMBEDDING_PROVIDER']=args.embedding or ('mock' if args.provider=='smoke' else 'ollama')
    adapter=None
    if args.provider!='smoke':
        router=ModelRouter(args.provider,args.model);adapter=router._adapter(args.provider,args.model)
        if hasattr(adapter.client,'with_options'):adapter.client=adapter.client.with_options(max_retries=0)
    experiments=['C','D'] if args.experiment=='both' else [args.experiment]
    c_cases={'all':C_CASES,'pilot':PILOT_C_CASES,'designed':DESIGNED_C_CASES}[args.c_dataset]
    d_cases={'all':D_CASES,'pilot':PILOT_D_CASES,'designed':DESIGNED_D_CASES}[args.d_dataset]
    jobs=[(e,g,c,i) for e in experiments for g in (C_GROUPS if e=='C' else D_GROUPS) if not args.groups or g in args.groups for c in (c_cases if e=='C' else d_cases) if not args.cases or c['id'] in args.cases for i in range(args.repeats)]
    if not jobs:p.error('no matching jobs')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    from backend.memory.embedding import embedding_model_name
    from backend.memory import prompts, extraction
    config=dict(provider=args.provider,model=args.model,embedding=embedding_model_name(),temperature=0.0,probe=args.probe,openrouter_provider=args.openrouter_provider,
                groq_reasoning_effort=os.getenv('GROQ_REASONING_EFFORT','low') if args.provider=='groq' else None,
                groq_max_completion_tokens=os.getenv('GROQ_MAX_COMPLETION_TOKENS','1024') if args.provider=='groq' else None,
                structured_mode=os.getenv(('LLM' if args.provider=='compatible' else args.provider.upper())+'_STRUCTURED_OUTPUT','auto'),
                prompt_sha256=hashlib.sha256((extraction.PRODUCT_BATCH_PROMPT+prompts.EVALUATOR_SYSTEM_PROMPT+prompts.CONFLICT_SYSTEM_PROMPT+DEDUP_ONLY_PROMPT).encode()).hexdigest(),
                fixtures_sha256=hashlib.sha256(json.dumps([C_CASES,D_CASES],ensure_ascii=False,sort_keys=True).encode()).hexdigest(),
                runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                extraction_protocol='json-source-index-v1',
                extraction_sha256=hashlib.sha256(b''.join((Path(extraction.__file__).parent/name).read_bytes() for name in ('extraction.py','extraction_input.py','pipeline.py'))).hexdigest())
    done=set()
    if args.resume and args.output.exists():
        for line in args.output.read_text(encoding='utf-8').splitlines():
            r=json.loads(line)
            if r.get('config')!=config:p.error('resume configuration differs')
            done.add((r['experiment'],r['group'],r['case'],r['repeat']))
    with args.output.open('a' if args.resume else 'x',encoding='utf-8') as out:
        for e,g,c,i in jobs:
            if (e,g,c['id'],i) in done:continue
            meter=Meter(adapter, mock_for(c,e) if args.provider=='smoke' else None,extra_body=routing)
            record=dict(experiment=e,group=g,case=c['id'],repeat=i,provider=args.provider,model=args.model,embedding=embedding_model_name(),gold=c,config=config)
            try:
                with tempfile.TemporaryDirectory(prefix='mori-ablation-') as tmp:
                    db=str(Path(tmp)/'test.db')
                    record.update((run_c if e=='C' else run_d)(db,c,g,meter))
                    if args.probe and not record.get('error'):record['probes']=run_probes(db,e,c,meter)
            except Exception as exc:record['error']=type(exc).__name__+': '+str(exc);logging.exception('case failed')
            record['calls']=meter.calls
            record['model_seconds']=sum(x['seconds'] for x in meter.calls)
            out.write(json.dumps(record,ensure_ascii=False)+'\n');out.flush()
            print(e,g,c['id'],i,'ERROR' if record.get('error') else 'OK',f'calls={len(meter.calls)}',flush=True)
            if args.stop_on_error and (record.get('error') or any(x.get('error') for x in meter.calls)):break
            if args.interval:time.sleep(args.interval)

if __name__=='__main__':main()
