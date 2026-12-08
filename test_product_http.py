"""Local HTTP smoke test, with a fixed model and no external API."""
import http.cookiejar
import json
import tempfile
import threading
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import app
from backend.database import init_db
from backend.model_router import ModelRouter
from backend.temporal import TAIPEI
from backend.memory.service import MemoryService
from backend.memory.repository import MemoryRepository
from backend.memory.models import SourceRef
from backend.memory.prompts import EVALUATOR_SYSTEM_PROMPT, SOURCE_SYSTEM_PROMPT, CONFLICT_SYSTEM_PROMPT
from backend.diary.prompts import SYSTEM_PROMPT, SOURCE_MATCH_SYSTEM_PROMPT, EDIT_SYSTEM_PROMPT


def main():
    day = datetime.now(TAIPEI).date().isoformat()
    with tempfile.TemporaryDirectory() as tmp, patch.object(app,'DB_PATH',str(Path(tmp)/'test.db')), patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock-http')), patch('backend.diary.service.hybrid_search',return_value=[]):
        init_db(app.DB_PATH)
        server=ThreadingHTTPServer(('127.0.0.1',0),app.MoriRequestHandler)
        router=ModelRouter('mock')
        server.model_router=router
        server.router_lock=threading.Lock()
        server.user_routers={}
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        base=f'http://127.0.0.1:{server.server_port}'
        client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        def api(path,payload=None):
            req=urllib.request.Request(base+path,data=json.dumps(payload).encode() if payload is not None else None,headers={'Content-Type':'application/json'})
            with client.open(req,timeout=10) as res: return json.load(res)
        def complete(system,user,**kw):
            data=json.loads(user)
            if system in (SOURCE_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
                value=data['candidate']['content']; evidence=[dict(source_index=i,quote=value) for i,s in enumerate(data['sources']) if value in s['text']]
                source_result=dict(supported=bool(evidence),reason='固定驗證',evidence=evidence)
                if system==SOURCE_SYSTEM_PROMPT or not source_result['supported']:
                    return json.dumps(source_result)
            if system in (CONFLICT_SYSTEM_PROMPT,EVALUATOR_SYSTEM_PROMPT):
                conflict_result=dict(comparisons=[dict(index=m['index'],relation='conflict',reason='固定判定') for m in data['candidates']],question='哪一筆正確？')
                if system==EVALUATOR_SYSTEM_PROMPT:
                    conflict_result.update(source_result)
                return json.dumps(conflict_result)
            if system==SYSTEM_PROMPT:
                return json.dumps(dict(title='午餐',content='午餐吃麵。'))
            if system==EDIT_SYSTEM_PROMPT:
                return json.dumps(dict(operations=[dict(action='update',memory_id=mid,reason='修正',changes={'content':'午餐吃飯'})]))
            if system==SOURCE_MATCH_SYSTEM_PROMPT:
                return json.dumps(dict(matches=[dict(ref=s['ref'],source_quote=s['text'],diary_quote=s['text']) for s in data['sources'] if s['text'] in data['content']]))
            raise AssertionError(system)
        try:
            assert client.open(base+'/',timeout=10).status==200
            user=api('/api/auth/register',dict(email='http@example.com',display_name='Test',password='test-password-123'))['user']['id']
            local=datetime.now(TAIPEI).isoformat()
            message=api('/api/chat/messages',dict(text='午餐吃麵。',request_id=str(uuid.uuid4()),local_sent_at=local,timezone='Asia/Taipei'))['messages'][0]
            assert message['local_sent_at']==local and message['timezone']=='Asia/Taipei' and message['sent_at'].endswith('+00:00')
            memory_service=MemoryService(MemoryRepository(app.DB_PATH),complete)
            mid=memory_service.add_memory(user,dict(content='午餐吃麵',kind='event',event_time={'start_date':day}),[SourceRef('message',message['id'])]).memory_id
            router.complete=complete
            assert api('/api/memories')['memories'][0]['event_time']['start_date']==day
            assert api('/api/topics/organize',{'extract':False})['memories'][0]['content']=='午餐吃麵'
            assert api('/api/snapshot')['tables']['event_time'][0]['memory_id']==mid
            generated=api('/api/diary/generate',{'date':day})
            assert generated['memory_ids']==[mid] and generated['message_ids']==[message['id']]
            edited=api('/api/diary/save',dict(diary_id=generated['diary_id'],revision=generated['revision'],content='午餐吃飯。'))
            assert edited['content']=='午餐吃飯。' and any(x['status']=='conflict' for x in edited['memory_changes'])
            review=api('/api/memory/reviews')['reviews'][0]
            selected=next(m['id'] for m in review['memories'] if m['status']=='pending')
            assert api('/api/memory/reviews/resolve',dict(id=review['id'],memory_id=selected))['review']['status']=='resolved'
            assert api('/api/diary?date='+day)['content']=='午餐吃飯。'
            from urllib.error import HTTPError
            anonymous=urllib.request.build_opener()
            try:
                anonymous.open(urllib.request.Request(base+'/api/memory/delete',data=json.dumps({'memory_id':selected}).encode(),headers={'Content-Type':'application/json'}),timeout=10)
                raise AssertionError('anonymous deletion accepted')
            except HTTPError as e:
                assert e.code==401
            removed=api('/api/memory/delete',{'memory_id':selected})
            assert removed['deleted_count']==1
            assert selected not in [m['id'] for m in api('/api/memories')['memories']]
            assert api('/api/diary?date='+day)['content']=='午餐吃飯。'
            assert api('/api/diary?date='+day)['needs_refresh']
            print('PASS: HTTP register, chat, memories, snapshot, topics, diary generate/edit, review resolution, authenticated deletion')
        finally:
            server.shutdown();server.server_close();worker.join()

if __name__=='__main__':main()
