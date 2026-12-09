"""Offline regressions for contextual source verification and extraction."""
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.agent_tools import execute_agent_tool
from backend.database import init_db, get_connection, db_recent_chat_messages, db_extraction_context
from backend.memory.context import dialogue_refs
from backend.memory.models import SourceRef, MemoryValidationError
from backend.memory.pipeline import run_extraction_batch
from backend.memory.repository import MemoryRepository
from backend.memory.service import MemoryService
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT
from backend.model_router import ModelRouter

U='USER'; ZONE='Asia/Taipei'
FIELDS=dict(content='使用者討厭番茄特有的氣味',kind='status')


def main():
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-context')):
        db=str(Path(tmp)/'test.db'); init_db(db)
        with get_connection(db) as c:
            for u in (U,'OTHER'):
                c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(u,u+'@example.com',u,'hash','2026-12-07T00:00:00+00:00'))
            for sid,u in [('S',U),('S2',U),('OTHER_S','OTHER')]:
                c.execute('INSERT INTO conversations VALUES (?,?,?)',(sid,u,'2026-12-07T00:00:00+00:00'))
            def msg(mid,role,text,minute,sid='S',u=U):
                c.execute('INSERT INTO messages(id,user_id,session_id,role,text,sent_at,local_sent_at,timezone) VALUES (?,?,?,?,?,?,?,?)',
                    (mid,u,sid,role,text,f'2026-12-07T05:{minute:02}:00+00:00',f'2026-12-07T13:{minute:02}:00+08:00',ZONE))
            msg('U0','user','今天吃過午餐了',0)
            msg('U1','user','我恨番茄',1)
            msg('A1','assistant','你是討厭番茄特有的氣味嗎？',2)
            msg('U2','user','對',3)
            msg('A2','assistant','你也討厭所有蔬菜嗎？',4)
            msg('U3','user','不是',5)
            msg('OTHER_U','user','其他使用者私密內容',2,'OTHER_S','OTHER')
            msg('S2_U','user','其他會話內容',2,'S2')
        history=db_recent_chat_messages(db,U,'S',3)
        assert [r['id'] for r in history]==['U2','A2','U3']
        history=db_recent_chat_messages(db,U,'S',6)[:3]
        assert [r['id'] for r in history]==['U0','U1','A1']
        calls=[]
        def complete(system,user,**kw):
            assert system==EVALUATOR_SYSTEM_PROMPT
            data=json.loads(user); calls.append(data)
            sources=data['sources']; i=data['primary_source_index']
            assert sources[i]['text']=='對'
            assert sources[i]['date'].endswith('+08:00')
            assert [r['id'] for r in sources[:i]]==['U0','U1']
            assert data['context'][1]==dict(role='user',source_index=1)
            assert data['context'][2]['role']=='assistant' and data['context'][2]['text']=='你是討厭番茄特有的氣味嗎？'
            assert all(s['id']!='A1' for s in sources)
            return json.dumps(dict(supported=True,reason='使用者明確確認',evidence=[dict(source_index=1,quote='我恨番茄'),dict(source_index=i,quote='對')],comparisons=[dict(index=r['index'],relation='duplicate',reason='同一事實') for r in data['candidates']],question=''))
        repo=MemoryRepository(db); service=MemoryService(repo,complete)
        result=execute_agent_tool(db,U,'write_memory',FIELDS,source_text='對',memory_service=service,local_sent_at='2026-12-07T13:03:00+08:00',timezone_name=ZONE,history=history)
        assert result['outcome']=='added' and len(calls)==1
        mid=result['memory_id']; virtual=result['source_message_id']
        with get_connection(db) as c:
            actual={r['message_id'] for r in c.execute('SELECT message_id FROM memory_sources WHERE memory_id=?',(mid,))}
            assert actual=={'U1',virtual},actual
        # Batch sees each message's own chronological context, not later replies or other sessions.
        def extractor(text):
            p=json.loads(text)
            assert len(p['targets'])==1 and p['targets'][0]['context_indices']==[0,1,2]
            assert [r['role'] for r in p['context']]==['user','user','assistant']
            assert p['context'][1]['text']=='我恨番茄'
            assert all(x not in text for x in ('A2','S2_U','OTHER_U','U1','U2'))
            return dict(facts=[dict(FIELDS,source_index=0,source_quote='對')])
        result=run_extraction_batch(db,U,extractor=extractor,memory_service=service,message_ids=['U2'])
        assert result['processed']==1 and result['duplicates']==1 and not result['error'],result
        assert len(calls)==2
        with get_connection(db) as c:
            assert {r['message_id'] for r in c.execute('SELECT message_id FROM memory_sources WHERE memory_id=?',(mid,))}=={'U1',virtual,'U2'}
        # Assistant words cannot be cited as user evidence, nor can old-only evidence pass.
        refs,ids=dialogue_refs(history,'U2')
        def reject_with(evidence):
            def bad(system,user,**kw):
                p=json.loads(user)
                return json.dumps(dict(supported=True,reason='bad',evidence=evidence,comparisons=[dict(index=r['index'],relation='duplicate',reason='bad') for r in p['candidates']]))
            try: MemoryService(repo,bad).add_memory(U,FIELDS,refs,context_message_ids=ids,primary_source_id='U2')
            except MemoryValidationError: return
            raise AssertionError('invalid evidence accepted')
        reject_with([dict(source_index=2,quote='你是討厭番茄特有的氣味嗎？')])
        reject_with([dict(source_index=1,quote='我恨番茄')])
        for bad_ids,bad_refs in [(('OTHER_U',),refs),(ids,(*refs,SourceRef('message','A1')))]:
            try: service.add_memory(U,FIELDS,bad_refs,context_message_ids=bad_ids,primary_source_id='U2')
            except MemoryValidationError: pass
            else: raise AssertionError('foreign/assistant source accepted')
        # Client/model cannot inject context IDs into tool arguments.
        try: execute_agent_tool(db,U,'write_memory',dict(FIELDS,history=history),source_text='對',memory_service=service)
        except ValueError: pass
        else: raise AssertionError('tool injected history')
        try: execute_agent_tool(db,U,'write_memory',FIELDS,source_text='不要記錄',memory_service=service,history=history)
        except ValueError: pass
        else: raise AssertionError('opt-out ignored')
        # Router forwards raw DB history, not rendered prompt or model-authored tool data.
        router=ModelRouter('ollama','test')
        with patch.object(router,'_run_agent',return_value='ok') as agent, patch('backend.model_router.hybrid_search',return_value=[]):
            router.generate(history,'對',db_path=db,user_id=U,local_sent_at='2026-12-07T13:03:00+08:00',timezone_name=ZONE)
            assert agent.call_args.kwargs['history']==history
        # Actual tool round trip through _run_agent (provider response is simulated).
        tool=SimpleNamespace(id='call1',function=SimpleNamespace(name='write_memory',arguments=json.dumps(FIELDS,ensure_ascii=False)),model_dump=lambda **kw: {'id':'call1','type':'function','function':{'name':'write_memory','arguments':json.dumps(FIELDS)}})
        class Adapter:
            def __init__(self): self.n=0
            def chat(self,messages,**kw):
                self.n+=1
                if self.n==1:
                    m=SimpleNamespace(content='',tool_calls=[tool])
                else:
                    response=json.loads(messages[-1]['content'])
                    assert response['outcome']=='duplicate',response
                    # Identical text on another timestamp must be a distinct primary source.
                    assert response['source_message_id']!=virtual
                    m=SimpleNamespace(content='原來是番茄的氣味啊。',tool_calls=[])
                return SimpleNamespace(choices=[SimpleNamespace(message=m)])
        adapter=Adapter()
        with patch.object(router,'_adapter',return_value=adapter), patch.object(router,'complete',side_effect=complete), patch('backend.model_router.hybrid_search',return_value=[]):
            assert router.generate(history,'對',db_path=db,user_id=U,local_sent_at='2026-12-07T13:06:00+08:00',timezone_name=ZONE)=='原來是番茄的氣味啊。'
        assert adapter.n==2 and len(calls)==3
        # Multiple messages in a chunk have distinct windows. No future dialogue is
        # supplied to Evaluator even though extraction sees multiple targets.
        with get_connection(db) as c:
            c.execute('DELETE FROM extraction_state WHERE user_id=? AND message_id=?',(U,'U2'))
        def multi_extract(text):
            p=json.loads(text)
            assert [t['index'] for t in p['targets']]==[0,1]
            assert [t['context_indices'] for t in p['targets']]==[[0,1,2],[0,1,2,3,4]]
            assert p['context'][3]['text']==p['targets'][0]['text']
            assert all(x not in text for x in ('U2','U3','A2'))
            return dict(facts=[dict(FIELDS,source_index=0,source_quote='對')])
        result=run_extraction_batch(db,U,extractor=multi_extract,memory_service=service,message_ids=['U2','U3'])
        assert result['processed']==2 and result['duplicates']==1 and not result['error'],result
        assert len(calls)==4
        print('PASS: chatbot context, actual agent tool round trip, batch confirmation and multiple target windows, chronology, ownership, exact quotes, source links, one evaluator call, opt-out and tool argument isolation')

if __name__=='__main__': main()
