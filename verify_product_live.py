"""Eight-message product acceptance. Dry plan by default; no formal research calls."""
import argparse
from contextlib import ExitStack
from datetime import timedelta
import importlib
import io
import logging
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
LIMITS = {"groq": 2, "gemini": 20, "embedding": 40}
MESSAGES = [
    "今天跟小安去喝咖啡，她點了抹茶拿鐵，我還是喝無糖拿鐵，我平常比較不喜歡喝甜的飲料。",
    "小安是我大學同學，我們認識三年了，平常有空就會一起出去。",
    "我們約好12月5日去駁二看展，下午兩點在入口集合。",
    "不過門票多少錢還不確定，小安說她晚點再查。",
    "我最近也開始學攝影，想存錢買一台相機。",
    "今天那家咖啡廳很安靜，我覺得很適合帶筆電去寫程式。",
    "我每個星期三晚上都會去學吉他，已經持續兩個月了。",
    "最近課業有點忙，不過我還是希望每天留一點時間休息。",
]


def seed_messages(db, uid, now):
    """Save same-day turns 30 seconds apart. Return user messages and the scan time."""
    from backend.database import db_save_chat_turn

    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    first = max(midnight, now - timedelta(seconds=30 * len(MESSAGES)))
    session = "ACCEPTANCE"
    messages = []
    for index, text in enumerate(MESSAGES, start=1):
        sent = first + timedelta(seconds=30 * (index - 1))
        user = {"id": f"U-{index}", "user_id": uid, "session_id": session,
                "role": "user", "text": text, "sent_at": sent.isoformat()}
        reply_at = sent + timedelta(seconds=5)
        reply = dict(user, id=f"A-{index}", role="assistant", sent_at=reply_at.isoformat(),
                     text="（驗收預植，未呼叫聊天模型）")
        db_save_chat_turn(db, uid, session, reply["sent_at"], [user, reply])
        messages.append(user)
    return messages, max(now, reply_at)


class BudgetStop(BaseException):
    """Do not let application fallback/retry handlers swallow the global stop."""


class HttpBudget:
    def __init__(self, path, *, require_keys=False):
        self.path = Path(path)
        self.counts = dict.fromkeys(LIMITS,0)
        self.require_keys = require_keys
        self.stage = "initialization"
        self.sequence = 0

    def check_key(self, url, headers):
        if not self.require_keys: return
        expected = os.environ["GROQ_API_KEY" if urlparse(str(url)).hostname == "api.groq.com" else "GEMINI_API_KEY"]
        normalized = {k.lower():v for k,v in headers.items()}
        if normalized.get("authorization") != "Bearer " + expected and normalized.get("x-goog-api-key") != expected:
            raise BudgetStop("request key does not match authorized environment")

    def record(self, identifier, **data):
        text = json.dumps(data,ensure_ascii=False,indent=2,default=str)
        for key in ("GROQ_API_KEY","GEMINI_API_KEY"):
            if os.getenv(key): text = text.replace(os.environ[key],"[REDACTED]")
        (self.path.parent/f"http_{identifier:03d}.json").write_text(text,encoding="utf-8")

    def before(self, url):
        parsed = urlparse(str(url))
        if parsed.scheme != "https": raise BudgetStop("unexpected transport")
        if parsed.hostname == "api.groq.com": kind = "groq"
        elif parsed.hostname == "generativelanguage.googleapis.com":
            kind = "embedding" if "embedcontent" in parsed.path.lower() else "gemini"
        else: raise BudgetStop("unexpected host")
        if self.counts[kind] >= LIMITS[kind]: raise BudgetStop(kind + " HTTP cap")
        self.counts[kind] += 1
        pending = self.path.with_suffix(".writing")
        pending.write_text(json.dumps(self.counts),encoding="utf-8")
        pending.replace(self.path)  # 計數在傳送前保存；逾時也計入，不自動重開批次。
        self.sequence += 1
        return self.sequence

    def install(self, stack):
        clients = set()
        for package in ("openai","groq"):
            base = importlib.import_module(package + "._base_client")
            transport = getattr(base,"httpx2",None) or getattr(base,"httpx",None)
            if transport is None: raise RuntimeError("unsupported SDK transport")
            clients.add(transport.Client)
        for client in clients:
            original = client._send_single_request
            def send(instance, request, _original=original, *args, **kwargs):
                self.check_key(request.url,request.headers)
                identifier = self.before(request.url)
                data = {"stage":self.stage,"host":request.url.host,"path":request.url.path,
                        "request":json.loads(request.content) if request.content else None,"started_at":time.time()}
                self.record(identifier,**data,status="pending")
                try:
                    response = _original(instance,request,*args,**kwargs)
                    response.read()
                    try: payload=response.json()
                    except ValueError: payload=response.text
                    self.record(identifier,**data,status=response.status_code,response=payload,seconds=time.time()-data["started_at"])
                    return response
                except Exception as exc:
                    self.record(identifier,**data,status="transport_error",error=type(exc).__name__,seconds=time.time()-data["started_at"])
                    raise
            stack.enter_context(patch.object(client,"_send_single_request",send))
        original_open = urllib.request.OpenerDirector.open
        def open_request(instance, request, *args, **kwargs):
            url = request.full_url if hasattr(request,"full_url") else request
            self.check_key(url,dict(request.header_items()) if hasattr(request,"header_items") else {})
            identifier = self.before(url)
            data = {"stage":self.stage,"host":urlparse(url).hostname,"path":urlparse(url).path,
                    "request":json.loads(request.data) if getattr(request,"data",None) else None,"started_at":time.time()}
            self.record(identifier,**data,status="pending")
            try:
                with original_open(instance,request,*args,**kwargs) as response:
                    body = response.read()
                    self.record(identifier,**data,status=response.status,response=json.loads(body),seconds=time.time()-data["started_at"])
                return io.BytesIO(body)
            except Exception as exc:
                error_body = exc.read().decode("utf-8",errors="replace") if hasattr(exc,"read") else None
                self.record(identifier,**data,status=getattr(exc,"code","transport_error"),error=type(exc).__name__,response=error_body)
                raise
        stack.enter_context(patch.object(urllib.request.OpenerDirector,"open",open_request))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize",choices=["EIGHT-MESSAGE-PRODUCT"])
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    if not args.authorize:
        print(json.dumps({"http_caps":LIMITS,"messages":8,"real_requests":0},ensure_ascii=False))
        return
    if not args.output or not all(os.getenv(key) for key in ("GROQ_API_KEY","GEMINI_API_KEY")):
        parser.error("requires a new output directory and both provider keys")
    args.output.mkdir(parents=True,exist_ok=False)
    import app
    from backend.database import init_db,db_insert_user,db_list_memories,db_list_reviews,db_topic_claims,get_connection
    from backend.diary import read_diary,saved_diary,organize_topics
    from backend.model_router import ModelRouter
    from backend.temporal import reference_time
    os.environ["EMBEDDING_PROVIDER"] = "gemini"
    db = str(args.output/"acceptance.db")
    init_db(db)
    now = reference_time(); day = now.date().isoformat(); uid = "PRODUCT_ACCEPTANCE"
    db_insert_user(db,{"id":uid,"email":"acceptance@example.invalid","display_name":"虛構驗收", "created_at":now.isoformat()},"!DISABLED!")
    messages, scan_at = seed_messages(db, uid, now)
    router = ModelRouter("gemini","gemini-3.5-flash-lite")
    server = SimpleNamespace(model_router=router,user_routers={},router_lock=threading.Lock())
    budget = HttpBudget(args.output/"http_counts.json",require_keys=True)
    handler = logging.FileHandler(args.output/"extraction.log",encoding="utf-8")
    logging.getLogger("mori.extraction").addHandler(handler)
    logging.getLogger("mori.extraction").setLevel(logging.INFO)
    report = {"status":"started","models":{"chat":router.model,"extraction":"openai/gpt-oss-20b","embedding":"gemini-embedding-001"},"steps":{}}
    report.update(seed_messages=messages, background_scan_at=scan_at.isoformat())
    os.environ["GEMINI_EMBEDDING_MODEL"] = "gemini-embedding-001"
    def capture(name, operation):
        budget.stage = name
        try: report["steps"][name] = operation()
        except Exception as exc: report["steps"][name] = {"error_type":type(exc).__name__}
    try:
        with ExitStack() as stack:
            budget.install(stack)
            capture("background",lambda:app._auto_extract_tick(server,db,now=scan_at))
            report["background_memories"] = db_list_memories(db,uid)
            capture("diary",lambda:read_diary(db,uid,day,complete=router.complete,
                extractor=app.product_extractor(router),incremental=True))
            capture("topics",lambda:organize_topics(db,uid,router.complete))
            report["topic_claims"] = db_topic_claims(db,uid)
            budget.stage = "reread"
            before = dict(budget.counts)
            report["steps"]["reread"] = saved_diary(db,uid,day)
            report["steps"]["topics_reread"] = db_topic_claims(db,uid,materialize=True)
            report["reread_http_delta"] = {key:budget.counts[key]-before[key] for key in before}
            assert budget.counts == before
            report["memories"] = db_list_memories(db,uid)
            report["reviews"] = db_list_reviews(db,uid)
            report["status"] = "captured_requires_human_review"
    except BudgetStop as exc:
        report.update(status="budget_stopped",reason=str(exc))
    except Exception as exc:
        report.update(status="failed",reason=type(exc).__name__)
    finally:
        handler.close()
        logging.getLogger("mori.extraction").removeHandler(handler)
        report["memories"] = db_list_memories(db,uid)
        report["reviews"] = db_list_reviews(db,uid)
        report["topic_claims"] = db_topic_claims(db,uid)
        with get_connection(db) as conn:
            report["extraction_state"] = [dict(row) for row in conn.execute("SELECT * FROM extraction_state WHERE user_id=?",(uid,))]
            report["extraction_failures"] = [dict(row) for row in conn.execute("SELECT * FROM extraction_failures WHERE user_id=?",(uid,))]
            report["embeddings"] = [dict(row) for row in conn.execute("SELECT memory_id,embedding_model,dimension,length(vector_json) AS stored_chars FROM memory_search WHERE user_id=?",(uid,))]
        report["http_counts"] = budget.counts
        (args.output/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"status":report["status"],"http_counts":budget.counts}))


if __name__ == "__main__": main()
