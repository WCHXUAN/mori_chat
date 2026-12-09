"""Offline contract tests: no API keys/network/SDK needed."""
from types import SimpleNamespace
from unittest.mock import patch
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import http.cookiejar
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

import app
from backend.model_router import ModelRouter, GeminiChatError
from backend.models import OpenAICompatibleAdapter, GroqAdapter, OpenRouterAdapter
from backend.memory.pipeline import mock_extractor
from backend.memory.extraction import ExtractionError

class Client:
    def __init__(self, content=None, error=None):
        self.calls = []
        self.content = content or json.dumps({'facts':[{'content':'使用者討厭番茄','kind':'status','source_quote':'我討厭番茄','source_index':0}]},ensure_ascii=False)
        self.error = error
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
    def create(self, **kw):
        self.calls.append(kw)
        if self.error: raise self.error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))])



def test_http_preview():
    from backend.database import init_db
    with tempfile.TemporaryDirectory() as temp, patch.object(app, 'DB_PATH', str(Path(temp)/'test.db')):
        init_db(app.DB_PATH)
        server=ThreadingHTTPServer(('127.0.0.1',0),app.MoriRequestHandler)
        server.model_router=ModelRouter('mock')
        server.router_lock=threading.Lock()
        server.user_routers={}
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        browser=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        def post(path, data):
            req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+path,data=json.dumps(data).encode(),headers={'Content-Type':'application/json'})
            with browser.open(req,timeout=10) as res: return json.load(res)
        try:
            user=post('/api/auth/register',dict(email='adapter@example.com',display_name='Adapter',password='test-password-123'))['user']['id']
            configured=post('/api/chat/config',dict(provider='openrouter',model='openai/gpt-oss-20b'))
            assert configured['provider']=='openrouter'
            r=server.user_routers[user]
            c=Client()
            r.adapters[f'openrouter:{r.model}']=OpenRouterAdapter(r.model,client=c)
            assert post('/api/extract',dict(text='我討厭番茄'))['facts'][0]['kind']=='status'
            assert len(c.calls)==1
            class Limit(Exception): status_code=429
            c.error=Limit('private raw API detail')
            try: post('/api/extract',dict(text='我討厭番茄'))
            except urllib.error.HTTPError as exc:
                assert exc.code==429 and 'private raw API detail' not in exc.read().decode()
            else: raise AssertionError('preview failed to preserve HTTP 429')
            assert len(c.calls)==2
        finally:
            server.shutdown();server.server_close();worker.join()
    print('PASS: HTTP provider switch and /api/extract with selected adapter, HTTP 429')

def main():
    messages = [{'role':'system','content':'system'}, {'role':'user','content':'我討厭番茄'}]
    schema={'type':'json_schema','json_schema':{'name':'sample','strict':False,'schema':{'type':'object'}}}
    with patch.dict(os.environ, {'GROQ_API_KEY':'unused-groq','GEMINI_API_KEY':'unused-gemini','GROQ_STRUCTURED_OUTPUT':'auto','OPENROUTER_STRUCTURED_OUTPUT':'auto','LLM_STRUCTURED_OUTPUT':'prompt','OPENROUTER_API_KEY':'test','LLM_API_KEY':'custom','LLM_BASE_URL':'https://example.invalid/v1','LLM_MODEL':'sample'},clear=True):
        # All SDK construction uses OpenAI, including Groq; verify URL/key wiring.
        constructed=[]
        def openai(**kw):
            constructed.append(kw)
            return Client()
        with patch.dict(sys.modules, {'openai':SimpleNamespace(OpenAI=openai)}):
            for provider, url, key in [('groq','https://api.groq.com/openai/v1','unused-groq'),('openrouter','https://openrouter.ai/api/v1','test'),('compatible','https://example.invalid/v1','custom')]:
                r=ModelRouter(provider)
                r._adapter(provider)
                assert constructed[-1]['base_url']==url and constructed[-1]['api_key']==key
        c=Client(); a=GroqAdapter('openai/gpt-oss-20b',client=c)
        a.chat(messages,response_format=schema,max_output_tokens=3000,temperature=0.0,extra_body={'other':True})
        assert c.calls[-1]['response_format']==schema and c.calls[-1]['max_completion_tokens']==3000
        assert c.calls[-1]['extra_body']=={'reasoning_effort':'low','other':True}
        assert c.calls[-1]['temperature']==0.0
        tools=[{'type':'function','function':{'name':'example'}}]
        a.chat(messages,tools=tools)
        assert c.calls[-1]['tools']==tools and c.calls[-1]['tool_choice']=='auto'
        assert 'response_format' not in c.calls[-1]
        c=Client(); a=OpenAICompatibleAdapter('compatible','sample',client=c)
        a.chat(messages,response_format=schema,max_output_tokens=99)
        assert 'response_format' not in c.calls[-1] and c.calls[-1]['max_tokens']==99
        assert 'JSON Schema' in c.calls[-1]['messages'][0]['content'] and messages[0]['content']=='system'
        with patch.dict(os.environ,{'LLM_STRUCTURED_OUTPUT':'json_object'}):
            a.chat(messages,response_format=schema)
            assert c.calls[-1]['response_format']=={'type':'json_object'}
            assert 'JSON Schema' in c.calls[-1]['messages'][0]['content']
        with patch.dict(os.environ,{'LLM_STRUCTURED_OUTPUT':'schema'}):
            a.chat(messages,response_format=schema)
            assert c.calls[-1]['response_format']==schema
        # Presence of other keys must not switch the extraction provider.
        c=Client(); router=ModelRouter('openrouter')
        router.adapters[f'openrouter:{router.model}']=OpenRouterAdapter(router.model,client=c)
        for batch in (True,False):
            from backend.memory.extraction_input import preview_payload
            result=app.product_extractor(router,batch=batch)(json.dumps(preview_payload('我討厭番茄'),ensure_ascii=False) if batch else '我討厭番茄')
            assert result.facts[0].content=='使用者討厭番茄'
        assert len(c.calls)==2 and all(x['model']==router.model for x in c.calls)
        assert all(x['response_format']['json_schema']['name']=='extraction_result' for x in c.calls)
        assert all('JSON Schema' not in x['messages'][0]['content'] for x in c.calls)
        assert app.product_extractor(ModelRouter('mock')) is mock_extractor
        assert app.product_extractor(ModelRouter('mock'),batch=False) is None
        before=len(c.calls)
        assert app.product_extractor(router,batch=False)(' ').facts==[] and len(c.calls)==before
        # Rate limit propagation without switching to another provider or a format retry.
        class RateLimit(Exception): status_code=429
        c.error=RateLimit('SECRET raw error')
        try: app.product_extractor(router,batch=False)('我討厭番茄')
        except GeminiChatError as exc: assert exc.status==429 and 'SECRET' not in str(exc)
        else: raise AssertionError('429 swallowed')
        assert len(c.calls)==before+1
        c.error=None
        c.content=json.dumps({'facts':[{'content':'假的記憶','kind':'status','source_quote':'沒有這段引文','source_index':0}]})
        try: app.product_extractor(router,batch=False)('我討厭番茄')
        except ExtractionError: pass
        else: raise AssertionError('invalid quote accepted')
        # No production Python module may import Groq SDK.
        root=Path(__file__).resolve().parents[1]
        for path in [root/'app.py',*list((root/'backend').rglob('*.py'))]:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node,ast.ImportFrom): assert (node.module or '').split('.')[0]!='groq',path
                if isinstance(node,ast.Import): assert all(x.name.split('.')[0]!='groq' for x in node.names),path
        assert 'groq' not in (root/'requirements.txt').read_text().splitlines()
        test_http_preview()
    print('PASS: SDK construction, routing, schema/JSON/prompt modes, tool calling, limits, quote validation, 429, no Groq SDK dependency')

if __name__=='__main__': main()
