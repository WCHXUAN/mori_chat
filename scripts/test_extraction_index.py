"""Offline tests for JSON extraction, source-index schema and safe batch retry."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from backend.database import init_db, get_connection, db_pending_user_messages
from backend.memory.extraction import extract_with_model, extraction_response_format, ExtractionError
from backend.memory.extraction_input import build_batch_payload, preview_payload
from backend.memory.pipeline import run_extraction_batch

U = 'EXTRACT_TEST_USER'
T = '2026-12-08T04:00:00+00:00'
ZONE = 'Asia/Taipei'


def message(mid, text, minute, role='user'):
    return dict(id=mid, text=text, role=role, sent_at=f'2026-12-08T04:{minute:02d}:00+00:00',
                local_sent_at=f'2026-12-08T12:{minute:02d}:00+08:00', timezone=ZONE)


def fact(index, quote, **kw):
    return dict(content='使用者不吃香菜', kind='status', event_time=None,
                source_index=index, source_quote=quote, **kw)


def response(rows):
    return json.dumps({'facts': rows}, ensure_ascii=False)


def main():
    first=message('UUID-PRIVATE-1','我完全不吃香菜',2)
    second=message('UUID-PRIVATE-2','我最愛無糖綠茶',4)
    earlier=message('UUID-PRIVATE-0','剛剛去吃麵線',0)
    assistant=message('UUID-PRIVATE-A','加了哪些配料？',1,'assistant')
    later=message('UUID-PRIVATE-B','你還喜歡什麼飲料？',3,'assistant')
    optout=message('UUID-PRIVATE-N','不要記錄這件事',1)
    payload=build_batch_payload([first,second], {first['id']:[earlier,assistant,optout], second['id']:[earlier,assistant,optout,first,later]})
    assert [t['context_indices'] for t in payload['targets']]==[[0,1],[0,1,2,3]]
    assert payload['context'][2]['text']==first['text']
    assert all('UUID-PRIVATE' not in json.dumps(x) for x in (payload['targets'],payload['context']))
    assert '不要記錄' not in json.dumps(payload,ensure_ascii=False)
    for count in (1,2,12):
        schema=extraction_response_format(count)['json_schema']['schema']
        f=schema['$defs']['ExtractedFact']
        assert f['properties']['source_index']=={'type':'integer','enum':list(range(count))}
        assert 'source_index' in f['required'] and 'source_message_id' not in f['properties']
    calls=[]
    def complete(system,user,**kw):
        calls.append(json.loads(user))
        assert calls[-1]==payload and kw['temperature']==0
        assert kw['response_format']==extraction_response_format(2)
        assert 'source_index' in system
        # The invalid timestamp from the reported issue, and other malformed results.
        return response([fact(1,second['text']),fact(0,first['text']),
                         fact(first['local_sent_at'],first['text']),fact(True,first['text']),
                         fact(-1,first['text']),fact(2,first['text']),fact('0',first['text']),
                         fact(0,second['text']),fact(0,assistant['text']),fact(0,' '),
                         dict(content='舊格式',kind='status',source_message_id='UUID-PRIVATE-1',source_quote=first['text']),
                         dict(fact(1,second['text']),kind='event',event_time=None)])
    r=extract_with_model(json.dumps(payload),complete,validate_quotes=False)
    assert [f.source_index for f in r.facts]==[1,0] and len(calls)==1
    assert len(r._invalid_facts)==10,r._invalid_facts
    assert [f['reason'] for f in r._invalid_facts].count('invalid_source_index')==6
    assert [f['reason'] for f in r._invalid_facts].count('invalid_source_quote')==3
    assert r._invalid_facts[-1]['reason']=='invalid_event_or_memory_fields'
    assert 'source_message_id' not in r.model_dump()['facts'][0]
    # Preview wraps literal JSON text instead of interpreting it as a batch payload.
    literal='{"targets":[]}'
    def preview(system,user,**kw):
        p=json.loads(user); assert p['targets'][0]['text']==literal and p['context']==[]
        assert kw['response_format']==extraction_response_format(1)
        return response([fact(0,literal)])
    assert extract_with_model(literal,preview).facts[0].source_index==0
    assert not extract_with_model(' ',lambda *a,**k: (_ for _ in ()).throw(AssertionError('empty called'))).facts
    attempts=[]
    def bad_preview(*a,**kw):
        attempts.append(1); return response([fact(1,'我不吃香菜')])
    try: extract_with_model('我不吃香菜',bad_preview)
    except ExtractionError: pass
    else: raise AssertionError('invalid preview accepted')
    assert len(attempts)==2
    bad=dict(payload,targets=[dict(payload['targets'][0],context_indices=[3]),payload['targets'][1]])
    try: extract_with_model(bad,lambda *a,**kw: (_ for _ in ()).throw(AssertionError('future context called')),validate_quotes=False)
    except ValueError: pass
    else: raise AssertionError('future context accepted')

    # Actual pipeline and DB state: a valid fact survives an invalid fact from
    # another source. Only the affected source remains pending for retry.
    with tempfile.TemporaryDirectory() as tmp:
        db=str(Path(tmp)/'index.db');init_db(db)
        with get_connection(db) as conn:
            conn.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(U,'index@example.invalid','test','hash',T))
            for sid in ('S1','S2'):
                conn.execute('INSERT INTO conversations VALUES (?,?,?)',(sid,U,T))
            for row,sid in [(earlier,'S1'),(assistant,'S1'),(first,'S1'),(later,'S1'),(second,'S1'),(message('THIRD','我愛黑咖啡',5),'S2')]:
                conn.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at,local_sent_at,timezone) VALUES (?,?,?,?,?,?,?,?)',
                             (row['id'],U,sid,row['role'],row['text'],row['sent_at'],row['local_sent_at'],row['timezone']))
        writes=[]; batches=[]
        class Service:
            def add_memory(self,user_id,fields,refs,*,context_message_ids,primary_source_id):
                assert user_id==U and refs[-1].id==primary_source_id
                writes.append((primary_source_id,context_message_ids))
                return SimpleNamespace(status='added')
        def batch_complete(system,user,**kw):
            p=json.loads(user); batches.append(p)
            n=len(p['targets']); assert kw['response_format']==extraction_response_format(n)
            if n==2:
                return response([fact(1,p['targets'][1]['text']),fact(0,p['targets'][1]['text'])])
            return response([fact(0,p['targets'][0]['text'])])
        def extract(text):return extract_with_model(text,batch_complete,validate_quotes=False)
        ids=[first['id'],second['id'],'THIRD']
        result=run_extraction_batch(db,U,extractor=extract,memory_service=Service(),message_ids=ids)
        assert result['processed']==2 and result['stored']==2 and result['facts']==3 and result['discarded']==1 and result['incomplete']==1,result
        assert [w[0] for w in writes]==[second['id'],'THIRD']
        assert result['failures']==[dict(stage='extraction_source_validation',source_index=0,source_message_id=first['id'],reason='invalid_source_quote')]
        assert len(batches)==2 and [len(p['targets']) for p in batches]==[2,1]
        assert [m['id'] for m in db_pending_user_messages(db,U,message_ids=ids)]==[first['id']]
        result=run_extraction_batch(db,U,extractor=extract,memory_service=Service(),message_ids=ids)
        assert result['stored']==1 and result['processed']==1 and not result['error'],result
        assert writes[-1][0]==first['id'] and not db_pending_user_messages(db,U,message_ids=ids)
        # An unassignable index is not silently treated as the only target.
        with get_connection(db) as conn:
            conn.execute('DELETE FROM extraction_state WHERE user_id=? AND message_id=?',(U,first['id']))
        def wrong(text):return extract_with_model(text,lambda *a,**kw:response([fact(first['local_sent_at'],first['text'])]),validate_quotes=False)
        result=run_extraction_batch(db,U,extractor=wrong,memory_service=Service(),message_ids=[first['id']])
        assert result['processed']==0 and result['incomplete']==1 and result['discarded']==1 and result['failures'][0]['reason']=='invalid_source_index',result
        assert result['failures'][0]['source_message_id'] is None and len(writes)==3
    print('PASS: dynamic enum, JSON payload, strict integer types, no UUIDs, exact quotes, future context, preview, multi-session mapping, partial failure and retry')

if __name__=='__main__':main()
