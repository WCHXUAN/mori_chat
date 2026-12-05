import json, tempfile
from datetime import date
from unittest.mock import patch
from pathlib import Path
from backend.database import init_db,get_connection,db_store_memory
from backend.diary import DiaryRepository,DiaryGenerator,DiaryEditor,DiaryService,DiaryContext
from backend.diary.prompts import EDIT_SYSTEM_PROMPT
from backend.memory.pipeline import make_search_record

def main():
    with tempfile.TemporaryDirectory() as tmp, patch('backend.memory.pipeline.safe_embedding',return_value=([1.,0.],'mock')), patch('backend.diary.service.hybrid_search',return_value=[]):
        db=str(Path(tmp)/'test.db'); init_db(db); day=date(2026,12,4); t='2026-12-04T12:00:00+08:00'; u='U'
        with get_connection(db) as c:
            c.execute('INSERT INTO users VALUES (?,?,?,?,?,1)',(u,'test@example.com','test','hash',t))
            c.execute('INSERT INTO conversations VALUES (?,?,?)',('S',u,t))
            c.execute('INSERT INTO messages VALUES (?,?,?,?,?,?)',('MSG',u,'S','user','午餐吃咖哩飯。',t))
        for i,value in enumerate(['咖哩飯','參加會議','搭公車'],1):
            m=dict(id=f'M{i}',logical_id=f'L{i}',event_id=f'E{i}',topic_id='生活',subject_id='使用者',relation='事件',value=value,modality='已確定',valid_from=day.isoformat(),recorded_at=t,temporal_scope='單次事件')
            db_store_memory(db,u,m,make_search_record(m))
        def complete(system,user,**kwargs):
            if system!=EDIT_SYSTEM_PROMPT:return json.dumps(dict(title='日記',content='午餐吃咖哩飯。參加會議。搭公車。',memory_refs=['M1','M2','M3']))
            return json.dumps({'operations':[dict(action='update',memory_id='M1',reason='修正午餐',changes={'value':'牛肉麵'}),dict(action='delete',memory_id='M2',reason='沒有參加'),dict(action='unlink',memory_id='M3',reason='省略'),dict(action='add',reason='新增事件',memory=dict(topic_id='生活',subject_id='使用者',relation='事件',value='完成重構',modality='已確定',temporal_scope='單次事件',valid_from=day.isoformat()))]})
        repo=DiaryRepository(db); gen=DiaryGenerator(complete); svc=DiaryService(repo,gen,editor=DiaryEditor(complete)); result=gen.generate(DiaryContext(day,repo.get_day_memories(u,day),[],repo.get_day_messages(u,day))); old=repo.save(u,day,result,expected_revision=0); print('生成：',old['content'],old['memory_ids']); text='午餐吃牛肉麵。沒有參加會議。完成重構。'; edited=svc.edit_diary(u,old['diary_id'],text); print('編輯：',edited['content'],edited['memory_ids']); print(json.dumps(edited['memory_changes'],ensure_ascii=False,indent=2)); assert edited['content']==text and edited['revision']==2; assert len(repo.history(u,old['diary_id']))==1; assert len(edited['memory_ids'])==2
        with get_connection(db) as c:
            assert not c.execute('PRAGMA foreign_key_check').fetchall(); assert c.execute("SELECT status FROM memories WHERE id='M1'").fetchone()[0]=='corrected'; assert c.execute("SELECT status FROM memories WHERE id='M2'").fetchone()[0]=='corrected'; assert c.execute("SELECT status FROM memories WHERE id='M3'").fetchone()[0]=='current'
        assert svc.edit_diary(u,old['diary_id'],text)['state']=='unchanged'; print('PASS')
if __name__=='__main__':main()
