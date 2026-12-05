import json, uuid, hashlib
from datetime import datetime, timezone, timedelta
from ..database import get_connection, db_day_memories, db_user_messages_by_date_prefix, _insert_memory, VersionConflict
from ..temporal import local_instant

def now(): return datetime.now(timezone.utc).isoformat()

class DiaryRepository:
    def __init__(self, db_path): self.db_path=db_path
    def get_day_messages(self,user_id,day):
        rows=db_user_messages_by_date_prefix(self.db_path,user_id,[(day+timedelta(days=i)).isoformat() for i in (-1,0,1)])
        return [m for m in rows if local_instant(m['sent_at']).date()==day and not m['id'].startswith('U_CORR_')]
    def get_day_memories(self,user_id,day): return db_day_memories(self.db_path,user_id,day.isoformat())
    def fingerprint(self,user_id,day):
        data=[self.get_day_messages(user_id,day),[{k:m[k] for k in ('id','value','subject_id','relation','modality')} for m in self.get_day_memories(user_id,day)]]
        return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    def _read(self,c,u,where,key):
        r=c.execute(f'SELECT * FROM diaries WHERE user_id=? AND {where}=?',(u,key)).fetchone()
        if not r:return None
        d=dict(r); d['memory_ids']=[r[0] for r in c.execute('SELECT memory_id FROM diary_memories WHERE user_id=? AND diary_id=? ORDER BY memory_id',(u,d['diary_id']))]; return d
    def get(self,u,day):
        with get_connection(self.db_path) as c:return self._read(c,u,'entry_date',day.isoformat())
    def get_by_id(self,u,mid):
        with get_connection(self.db_path) as c:return self._read(c,u,'diary_id',mid)
    def get_linked_memories(self,u,mid):
        with get_connection(self.db_path) as c:return [dict(r) for r in c.execute('SELECT m.* FROM memories m JOIN diary_memories d ON m.id=d.memory_id AND m.user_id=d.user_id WHERE d.user_id=? AND d.diary_id=?',(u,mid))]
    def history(self,u,mid):
        with get_connection(self.db_path) as c:return [dict(r) for r in c.execute('SELECT * FROM diary_history WHERE user_id=? AND diary_id=? ORDER BY revision DESC',(u,mid))]
    def _archive(self,c,d):
        c.execute('INSERT INTO diary_history VALUES (?,?,?,?,?,?,?,?,?)',(d['user_id'],d['diary_id'],d['revision'],d['title'],d['content'],json.dumps(d['memory_ids']),d['generator'],d['generated_at'],now()))
    def _links(self,c,u,d,ids):
        for mid in ids:
            if not c.execute("SELECT 1 FROM memories WHERE user_id=? AND id=? AND status!='corrected'",(u,mid)).fetchone():raise VersionConflict('記憶已變更。')
        c.execute('DELETE FROM diary_memories WHERE user_id=? AND diary_id=?',(u,d))
        c.executemany('INSERT INTO diary_memories VALUES (?,?,?)',[(u,d,m) for m in sorted(set(ids))])
    def save(self,u,day,result,*,expected_revision,source_hash=''):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE'); old=self._read(c,u,'entry_date',day.isoformat())
            if (old['revision'] if old else 0)!=expected_revision:raise VersionConflict('日記已變更。')
            mid=old['diary_id'] if old else 'DIARY_'+uuid.uuid4().hex; t=now()
            if old:self._archive(c,old)
            c.execute('INSERT INTO diaries VALUES (?,?,?,?,?,?,0,?,?,?,?) ON CONFLICT(diary_id,user_id) DO UPDATE SET title=excluded.title,content=excluded.content,revision=excluded.revision,needs_refresh=0,generator=excluded.generator,generated_at=excluded.generated_at,updated_at=excluded.updated_at,source_hash=excluded.source_hash',(mid,u,day.isoformat(),result.title,result.content,expected_revision+1,result.generator,t,t,source_hash))
            self._links(c,u,mid,result.memory_ids); return self._read(c,u,'diary_id',mid)
    def apply_edit(self,u,old,linked,related,content,ops):
        mid=old['diary_id']; expected={m['id']:m for m in related+linked}; ids=set(old['memory_ids']); changes=[]
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE'); live=self._read(c,u,'diary_id',mid)
            if live!=old:raise VersionConflict('日記已變更。')
            for key in ids|{op['memory_id'] for op in ops if 'memory_id' in op}:
                r=c.execute('SELECT * FROM memories WHERE user_id=? AND id=?',(u,key)).fetchone()
                if not r or dict(r)!=expected.get(key):raise VersionConflict('記憶已變更。')
            self._archive(c,old); revision=old['revision']+1
            for op in ops:
                action=op['action']; key=op.get('memory_id'); new=None
                if action in ('update','delete'):
                    c.execute("UPDATE memories SET status='corrected' WHERE user_id=? AND id=?",(u,key)); ids.discard(key)
                    c.execute('UPDATE diaries SET needs_refresh=1, revision=revision+1 WHERE user_id=? AND diary_id!=? AND diary_id IN (SELECT diary_id FROM diary_memories WHERE user_id=? AND memory_id=?)',(u,mid,u,key))
                if action in ('add','update'):
                    m=op['memory']; new=m['id']
                    if action=='update':
                        # Insert via shared helper, then restore logical version; temporary logical ID avoids unique conflict.
                        _insert_memory(c,u,dict(m,logical_id='TMP_'+uuid.uuid4().hex),op['search'],[])
                        c.execute('UPDATE memories SET logical_id=?,version=?,valid_to=? WHERE user_id=? AND id=?',(m['logical_id'],m['version'],m['valid_to'],u,new))
                        for r in c.execute('SELECT * FROM memory_recurrences WHERE user_id=? AND memory_id=?',(u,key)).fetchall():
                            vals=dict(r); vals.update(id=uuid.uuid4().hex,memory_id=new); c.execute('INSERT INTO memory_recurrences ('+','.join(vals)+') VALUES ('+','.join('?' for _ in vals)+')',tuple(vals.values()))
                    else:_insert_memory(c,u,m,op['search'],[])
                    ids.add(new); c.execute('INSERT INTO memory_diary_sources VALUES (?,?,?,?)',(u,new,mid,revision))
                elif action=='unlink':ids.discard(key)
                elif action=='link':ids.add(key)
                changes.append({'action':action,'memory_id':key,'new_memory_id':new,'reason':op['reason']})
            self._links(c,u,mid,ids)
            c.execute("UPDATE diaries SET content=?,revision=?,generator='manual',updated_at=? WHERE user_id=? AND diary_id=?",(content,revision,now(),u,mid))
            c.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?)',(u,'DIARY_EDIT_'+uuid.uuid4().hex,json.dumps(old,ensure_ascii=False),json.dumps({'content':content,'operations':changes},ensure_ascii=False),'diary_edit',now()))
            return dict(self._read(c,u,'diary_id',mid),memory_changes=changes,state='edited')
