"""Persistence for the new memory API; all mutations share one transaction."""
import json
import uuid
from datetime import datetime, timezone
from ..database import get_connection, _insert_memory, VersionConflict, memory_row
from ..temporal import local_instant
from .models import MemoryValidationError, AddMemoryResult
from .fingerprint import memory_fingerprint


def now(): return datetime.now(timezone.utc).isoformat()
def new_id(prefix): return prefix + uuid.uuid4().hex

class MemoryRepository:
    def __init__(self, db_path): self.db_path=db_path

    @staticmethod
    def _user(c,u):
        schemas={r['name']:r['sql'] for r in c.execute("SELECT name,sql FROM sqlite_master WHERE name IN ('memories','memory_reviews')")}
        if "'pending'" not in schemas.get('memories','') or "'conflict'" not in schemas.get('memory_reviews','') or "'resolved'" not in schemas.get('memory_reviews',''):
            raise MemoryValidationError('記憶衝突 schema 尚未更新；請使用新資料庫（本版未提供舊 DB 遷移）。')
        if not c.execute('SELECT 1 FROM users WHERE id=? AND is_active=1',(u,)).fetchone():
            raise MemoryValidationError('使用者不存在或已停用。')

    @staticmethod
    def _sources(c,u,refs):
        result=[]
        for ref in refs:
            if ref.kind=='message' and ref.revision is None:
                row=c.execute("SELECT text,sent_at,local_sent_at,timezone FROM messages WHERE user_id=? AND id=? AND role='user'",(u,ref.id)).fetchone()
                if not row: raise MemoryValidationError('找不到使用者訊息來源。')
                from ..temporal import message_local
                result.append(dict(kind='message',id=ref.id,text=row['text'],date=message_local(row),timezone=row['timezone']))
            elif ref.kind=='diary' and type(ref.revision) is int and ref.revision>0:
                row=c.execute('SELECT content,generator,entry_date,timezone FROM diaries WHERE user_id=? AND diary_id=? AND revision=?',(u,ref.id,ref.revision)).fetchone()
                if not row:
                    row=c.execute('SELECT h.content,h.generator,d.entry_date,d.timezone FROM diary_history h JOIN diaries d ON h.user_id=d.user_id AND h.diary_id=d.diary_id WHERE h.user_id=? AND h.diary_id=? AND h.revision=?',(u,ref.id,ref.revision)).fetchone()
                if not row or row['generator']!='manual': raise MemoryValidationError('日記來源必須是使用者編輯過的指定版本。')
                result.append(dict(kind='diary',id=ref.id,revision=ref.revision,text=row['content'],date=row['entry_date'],timezone=row['timezone']))
            else: raise MemoryValidationError('無效的來源類型或版本。')
        return result

    @staticmethod
    def _current(c,u):
        return [memory_row(c,r) for r in c.execute("SELECT m.*,s.embedding_model,s.dimension,s.vector_json,(SELECT MAX(v.version) FROM memories v WHERE v.user_id=m.user_id AND v.logical_id=m.logical_id) AS latest_version FROM memories m LEFT JOIN memory_search s ON m.user_id=s.user_id AND m.id=s.memory_id WHERE m.user_id=? AND m.status='current' ORDER BY m.id",(u,))]

    @staticmethod
    def _context(c,u,ids):
        from ..temporal import message_local
        result=[]
        for mid in ids:
            row=c.execute("SELECT id,role,text,sent_at,local_sent_at,timezone FROM messages WHERE user_id=? AND id=? AND role IN ('user','assistant') AND id NOT GLOB 'U_CORR_*'",(u,mid)).fetchone()
            if not row: raise MemoryValidationError('找不到對話上下文。')
            result.append(dict(id=mid,role=row['role'],text=row['text'],date=message_local(row),timezone=row['timezone']))
        return result

    def dialogue_snapshot(self,u,refs,context_ids):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN'); self._user(c,u)
            return self._sources(c,u,refs),self._current(c,u),self._context(c,u,context_ids)

    def snapshot(self,u,refs):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN'); self._user(c,u)
            return self._sources(c,u,refs),self._current(c,u)

    def _verify(self,c,u,refs,sources,current):
        self._user(c,u)
        if self._sources(c,u,refs)!=sources or self._current(c,u)!=current:
            raise VersionConflict('來源或 current 記憶已變更，請重試。')

    @staticmethod
    def _store(c,u,m,search,evidence):
        messages=[{'message_id':e['id'],'quote':e['quote']} for e in evidence if e['kind']=='message']
        _insert_memory(c,u,m,search,messages)
        for e in evidence:
            if e['kind']=='diary':
                c.execute('INSERT OR IGNORE INTO memory_diary_sources VALUES (?,?,?,?)',(u,m['id'],e['id'],e['revision']))

    def commit_add(self,u,refs,sources,current,m,search,evidence,duplicates,conflicts,question,replacements=None,*,context_ids=(),context=()):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            if context_ids and self._context(c,u,context_ids)!=context:
                raise VersionConflict('對話上下文已變更，請重試。')
            m=dict(m,recorded_at=now())
            return self._commit_add(c,u,refs,sources,current,m,search,evidence,duplicates,conflicts,question,replacements)

    def delete_memory(self, u, memory_id):
        """Delete the selected logical chain, without deleting original messages.

        Reject a deletion that would leave another pending candidate without an
        open review. All dependent changes are atomic and require no model call.
        """
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise MemoryValidationError('請指定記憶 ID。')
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            self._user(c, u)
            target = c.execute('SELECT logical_id FROM memories WHERE user_id=? AND id=?', (u, memory_id)).fetchone()
            if target is None:
                raise MemoryValidationError('找不到指定記憶。')
            ids = {r[0] for r in c.execute('SELECT id FROM memories WHERE user_id=? AND logical_id=?', (u, target['logical_id']))}
            # Read review relations before deleting; candidate_json may also
            # reference a former member after rechecking.
            review_ids = set()
            open_members = {}
            for review in c.execute('SELECT * FROM memory_reviews WHERE user_id=?', (u,)):
                rid = review['id']
                members = {r[0] for r in c.execute('SELECT memory_id FROM memory_review_members WHERE user_id=? AND review_id=?', (u, rid))}
                final = c.execute('SELECT memory_id FROM memory_review_resolutions WHERE user_id=? AND review_id=?', (u, rid)).fetchone()
                data = json.loads(review['candidate_json'])
                referenced = members | {review['existing_memory_id'], data.get('candidate_memory_id'), data.get('source_candidate_memory_id')}
                referenced.update(data.get('duplicates') or [])
                referenced.update(data.get('conflicts') or [])
                if final: referenced.add(final['memory_id'])
                if ids & referenced: review_ids.add(rid)
                if review['status'] == 'open': open_members[rid] = members
            affected_pending = set().union(*(open_members[rid] for rid in review_ids & open_members.keys())) - ids
            surviving_members = set().union(*(members for rid, members in open_members.items() if rid not in review_ids))
            for mid in affected_pending - surviving_members:
                row = c.execute('SELECT status FROM memories WHERE user_id=? AND id=?', (u, mid)).fetchone()
                if row and row['status'] == 'pending':
                    raise VersionConflict('此記憶涉及其他待確認記憶；請先刪除不需要的待確認記憶，或解決該衝突。')
            affected = {r[0] for r in c.execute('SELECT diary_id,memory_id FROM diary_memories WHERE user_id=?', (u,)) if r['memory_id'] in ids}
            # Preserve diary text and its previous link snapshot, but leave
            # source_hash unchanged so the existing stale check still works.
            for did in sorted(affected):
                d = c.execute('SELECT * FROM diaries WHERE user_id=? AND diary_id=?', (u, did)).fetchone()
                mids = [r[0] for r in c.execute('SELECT memory_id FROM diary_memories WHERE user_id=? AND diary_id=? ORDER BY memory_id', (u, did))]
                message_ids = [r[0] for r in c.execute('SELECT message_id FROM diary_messages WHERE user_id=? AND diary_id=? ORDER BY message_id', (u, did))]
                c.execute('INSERT INTO diary_history(user_id,diary_id,revision,title,content,memory_ids,generator,generated_at,archived_at,message_ids) VALUES (?,?,?,?,?,?,?,?,?,?)', (u,did,d['revision'],d['title'],d['content'],json.dumps(mids),d['generator'],d['generated_at'],now(),json.dumps(message_ids)))
                c.execute('UPDATE diaries SET revision=revision+1,updated_at=? WHERE user_id=? AND diary_id=?', (now(),u,did))
            c.executemany('DELETE FROM memory_reviews WHERE user_id=? AND id=?', [(u,rid) for rid in sorted(review_ids)])
            c.executemany('DELETE FROM diary_memories WHERE user_id=? AND memory_id=?', [(u,mid) for mid in sorted(ids)])
            c.executemany('DELETE FROM memories WHERE user_id=? AND id=?', [(u,mid) for mid in sorted(ids)])
            # The FK cascades delete search vectors, event_time and sources.
            return dict(deleted_count=len(ids), deleted_memory_ids=sorted(ids), affected_diaries=len(affected), deleted_reviews=len(review_ids))

    @staticmethod
    def _attach_evidence(c,u,mid,evidence):
        for e in evidence:
            if e['kind']=='message':
                c.execute('INSERT OR IGNORE INTO memory_sources(user_id,memory_id,message_id,quote) VALUES (?,?,?,?)',(u,mid,e['id'],e['quote']))
            elif e['kind']=='diary':
                c.execute('INSERT OR IGNORE INTO memory_diary_sources VALUES (?,?,?,?)',(u,mid,e['id'],e['revision']))

    def _commit_add(self,c,u,refs,sources,current,m,search,evidence,duplicates,conflicts,question,replacements=None,exclude_diary_id=None):
        self._verify(c,u,refs,sources,current)
        if replacements:
            if duplicates or conflicts or len(replacements)!=1:
                raise MemoryValidationError('自動修改計畫不一致。')
            mid,decision=next(iter(replacements.items()))
            old=next((r for r in current if r['id']==mid),None)
            action=decision['decision']
            if not old or action not in ('corrected','updated') or m['logical_id']!=old['logical_id'] or m['version']!=old.get('latest_version',old['version'])+1:
                raise VersionConflict('自動修改的目標或版本不一致。')
            if action=='updated' and not (old['kind']==m['kind']=='status'):
                raise MemoryValidationError('狀態更新僅適用 status。')
            i,q=decision['source_index'],decision['quote']
            if not 0<=i<len(sources) or not q.strip() or q not in sources[i]['text']:
                raise MemoryValidationError('修改缺少來源支持。')
            # Preserve the original version and its sources.
            c.execute('UPDATE memories SET status=? WHERE user_id=? AND id=?',('corrected' if action=='corrected' else 'historical',u,mid))
            self._store(c,u,m,search,[*evidence,dict(sources[i],quote=q)])
            if action=='corrected': self._move_diary_links(c,u,[mid],m['id'],exclude_diary_id=exclude_diary_id)
            c.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?)',(u,new_id('AUTO_'),json.dumps(old,ensure_ascii=False),json.dumps({'memory_id':m['id'],'decision':decision},ensure_ascii=False),'memory_auto_'+action,now()))
            return AddMemoryResult(action,m['id'],reason=decision['reason'])
        if duplicates and not conflicts:
            self._attach_evidence(c,u,duplicates[0],evidence)
            return AddMemoryResult('duplicate',duplicates[0])
        if conflicts:
            # If the candidate is also a duplicate, reuse its existing ID;
            # a duplicate must never create another memory row.
            target=duplicates[0] if duplicates else m['id']
            existing_ids=set(conflicts)|set(duplicates)
            for r in c.execute("SELECT r.id,r.candidate_json FROM memory_reviews r WHERE r.user_id=? AND r.kind='conflict' AND r.status='open'",(u,)):
                payload=json.loads(r['candidate_json']); mid=payload.get('candidate_memory_id')
                old=c.execute("SELECT * FROM memories WHERE user_id=? AND id=? AND status IN ('pending','current')",(u,mid)).fetchone()
                members={x[0] for x in c.execute('SELECT memory_id FROM memory_review_members WHERE user_id=? AND review_id=?',(u,r['id']))}
                if old and ((duplicates and mid==target and members==existing_ids) or (not duplicates and old['status']=='pending' and memory_fingerprint(memory_row(c,old))==memory_fingerprint(m) and members-{mid}==existing_ids)):
                    self._attach_evidence(c,u,mid,evidence)
                    return AddMemoryResult('conflict',mid,r['id'],question)
            if duplicates:
                self._attach_evidence(c,u,target,evidence)
            if not duplicates:
                self._store(c,u,m,search,evidence)
                c.execute("UPDATE memories SET status='pending' WHERE user_id=? AND id=?",(u,target))
            rid=new_id('REV_')
            c.execute("INSERT INTO memory_reviews (id,user_id,kind,status,question,candidate_json,created_at) VALUES (?,?,'conflict','open',?,?,?)",(rid,u,question,json.dumps({'candidate_memory_id':target,'source_candidate_memory_id':target,'duplicates':duplicates,'conflicts':conflicts,'evidence':evidence},ensure_ascii=False),now()))
            c.executemany('INSERT INTO memory_review_members VALUES (?,?,?)',[(u,rid,mid) for mid in sorted(existing_ids|{target})])
            return AddMemoryResult('conflict',target,rid,question)
        self._store(c,u,m,search,evidence)
        return AddMemoryResult('added',m['id'])


    def commit_prepared(self,c,u,plan,*,exclude_diary_id=None):
        """Commit a prepared addition in a caller-owned transaction; no network calls."""
        if plan.rejection is not None:
            self._verify(c,u,plan.refs,plan.sources,plan.current)
            return AddMemoryResult('unsupported',reason=plan.rejection)
        return self._commit_add(c,u,plan.refs,plan.sources,plan.current,plan.candidate,
                                plan.search,plan.evidence,plan.duplicates,plan.conflicts,plan.question,plan.replacements,exclude_diary_id)

    @staticmethod
    def _review(c,u,rid):
        r=c.execute("SELECT * FROM memory_reviews WHERE user_id=? AND id=? AND kind='conflict'",(u,rid)).fetchone()
        if not r: raise MemoryValidationError('找不到衝突。')
        result=dict(r)
        result['memories']=[memory_row(c,m) for m in c.execute('SELECT m.* FROM memories m JOIN memory_review_members r ON r.user_id=m.user_id AND r.memory_id=m.id WHERE r.user_id=? AND r.review_id=? ORDER BY m.id',(u,rid))]
        final=c.execute('SELECT memory_id,decisions_json FROM memory_review_resolutions WHERE user_id=? AND review_id=?',(u,rid)).fetchone()
        result['selected_memory_id']=final['memory_id'] if final else None
        result['decisions']=json.loads(final['decisions_json']) if final else None
        result['stale']=result['status']=='open' and any(m['status'] not in ('current','pending') for m in result['memories'])
        return result

    def get_review(self,u,rid):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN'); self._user(c,u); return self._review(c,u,rid)

    def list_reviews(self,u,status='open'):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN'); self._user(c,u)
            return [self._review(c,u,r[0]) for r in c.execute("SELECT id FROM memory_reviews WHERE user_id=? AND kind='conflict' AND status=? ORDER BY created_at,id",(u,status))]

    @staticmethod
    def _search(c,u,mid):
        row=c.execute('SELECT * FROM memory_search WHERE user_id=? AND memory_id=?',(u,mid)).fetchone()
        if not row: raise MemoryValidationError('候選記憶缺少搜尋索引。')
        return dict(row)

    def review_snapshot(self,u,rid,candidate_id=None):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN'); self._user(c,u)
            review=self._review(c,u,rid)
            if review['status']!='open': raise MemoryValidationError('只能重新檢查未解決的衝突。')
            candidate_id=candidate_id or json.loads(review['candidate_json'])['candidate_memory_id']
            candidate=next((m for m in review['memories'] if m['id']==candidate_id and m['status'] in ('current','pending')),None)
            if not candidate: raise MemoryValidationError('原候選已失效，請指定仍有效的衝突成員。')
            return review,candidate,self._search(c,u,candidate_id),self._current(c,u)

    def refresh_review(self,u,review,candidate,search,current,duplicates,conflicts,question):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE'); self._user(c,u)
            if self._review(c,u,review['id'])!=review or self._current(c,u)!=current or self._search(c,u,candidate['id'])!=search:
                raise VersionConflict('重新檢查期間記憶已變更，請重試。')
            rid=review['id']; mid=candidate['id']
            # Preserve any still-pending member; otherwise rechecking could strand it.
            pending={m['id'] for m in review['memories'] if m['status']=='pending'}
            if pending-{mid}: raise MemoryValidationError('請指定仍待確認的候選記憶。')
            payload=json.loads(review['candidate_json'])
            payload.update(candidate_memory_id=mid,duplicates=duplicates,conflicts=conflicts)
            if not conflicts:
                question='原衝突已消失。請選擇要保留的記憶。'
            c.execute('DELETE FROM memory_review_members WHERE user_id=? AND review_id=?',(u,rid))
            c.executemany('INSERT INTO memory_review_members VALUES (?,?,?)',[(u,rid,k) for k in sorted(set(duplicates)|set(conflicts)|{mid})])
            c.execute('UPDATE memory_reviews SET candidate_json=?,question=? WHERE user_id=? AND id=?',(json.dumps(payload,ensure_ascii=False),question,u,rid))
            after=self._review(c,u,rid)
            c.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?)',(u,new_id('RECHECK_'),json.dumps(review,ensure_ascii=False),json.dumps(after,ensure_ascii=False),'memory_conflict_recheck',now()))
            return after

    @staticmethod
    def _move_diary_links(c,u,old_ids,new,*,exclude_diary_id=None):
        # Archive the original links exactly once per affected diary. Its
        # source_hash remains the generation baseline; never refresh it here.
        if not old_ids: return
        placeholders=','.join('?' for _ in old_ids)
        affected=c.execute(f'SELECT DISTINCT diary_id FROM diary_memories WHERE user_id=? AND memory_id IN ({placeholders})',(u,*old_ids)).fetchall()
        for row in affected:
            did=row['diary_id']
            if did==exclude_diary_id: continue
            d=c.execute('SELECT * FROM diaries WHERE user_id=? AND diary_id=?',(u,did)).fetchone()
            mids=[r[0] for r in c.execute('SELECT memory_id FROM diary_memories WHERE user_id=? AND diary_id=? ORDER BY memory_id',(u,did))]
            message_ids=[r[0] for r in c.execute('SELECT message_id FROM diary_messages WHERE user_id=? AND diary_id=? ORDER BY message_id',(u,did))]
            c.execute('INSERT INTO diary_history(user_id,diary_id,revision,title,content,memory_ids,generator,generated_at,archived_at,message_ids) VALUES (?,?,?,?,?,?,?,?,?,?)',(u,did,d['revision'],d['title'],d['content'],json.dumps(mids),d['generator'],d['generated_at'],now(),json.dumps(message_ids)))
            c.execute('UPDATE diaries SET revision=revision+1,updated_at=? WHERE user_id=? AND diary_id=?',(now(),u,did))
        c.execute(f'INSERT OR IGNORE INTO diary_memories(user_id,diary_id,memory_id) SELECT user_id,diary_id,? FROM diary_memories WHERE user_id=? AND memory_id IN ({placeholders})',(new,u,*old_ids))
        c.execute(f'DELETE FROM diary_memories WHERE user_id=? AND memory_id IN ({placeholders})',(u,*old_ids))

    def commit_resolution(self,u,review,selected,decisions,*,new=None,search=None,evidence=None,refs=(),sources=None,current=None):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE'); self._user(c,u)
            live=self._review(c,u,review['id'])
            if live!=review or live['status']!='open' or live['stale']:
                raise VersionConflict('衝突已解決或成員已變更，需重新檢查。')
            members={m['id']:m for m in live['memories']}
            if new is not None:
                self._verify(c,u,refs,sources,current)
                new=dict(new,recorded_at=now())
                if selected!=new['id'] or set(decisions)!=set(members): raise MemoryValidationError('解決計畫不完整。')
                # Keep the existing logical chain if precisely one current predecessor is updated.
                updated=[members[k] for k,v in decisions.items() if v=='updated']
                if len(updated)==1:
                    predecessor=updated[0]
                    new=dict(new,logical_id=predecessor['logical_id'])
                    version=c.execute('SELECT MAX(version) FROM memories WHERE user_id=? AND logical_id=?',(u,new['logical_id'])).fetchone()[0]+1
                    self._store(c,u,dict(new,logical_id=new_id('TMP_')),search,evidence)
                    c.execute('UPDATE memories SET logical_id=?,version=? WHERE user_id=? AND id=?',(new['logical_id'],version,u,selected))
                else: self._store(c,u,new,search,evidence)
                c.execute('INSERT INTO memory_review_members VALUES (?,?,?)',(u,review['id'],selected))
            else:
                if selected not in members or set(decisions)!=set(members)-{selected}: raise MemoryValidationError('選定記憶或決策無效。')
                c.execute("UPDATE memories SET status='current' WHERE user_id=? AND id=? AND status='pending'",(u,selected))
            for mid,decision in decisions.items():
                old=members[mid]
                if decision=='corrected':
                    c.execute("UPDATE memories SET status='corrected' WHERE user_id=? AND id=?",(u,mid))
                elif decision=='updated' and new is not None and old['status']=='current':
                    if old['kind'] != new['kind']:
                        raise MemoryValidationError('updated 必須保留記憶種類；種類錯誤請使用 corrected。')
                    c.execute("UPDATE memories SET status='historical' WHERE user_id=? AND id=?",(u,mid))
                else: raise MemoryValidationError('無效的解決決策；pending 不可標 updated。')
            self._move_diary_links(c,u,[mid for mid,decision in decisions.items() if decision=='corrected'],selected)
            c.execute("UPDATE memory_reviews SET status='resolved',resolved_at=? WHERE user_id=? AND id=?",(now(),u,review['id']))
            c.execute('INSERT INTO memory_review_resolutions VALUES (?,?,?,?)',(u,review['id'],selected,json.dumps(decisions,ensure_ascii=False,sort_keys=True)))
            c.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?)',(u,new_id('CONFLICT_'),json.dumps(live,ensure_ascii=False),json.dumps({'selected_memory_id':selected,'decisions':decisions},ensure_ascii=False),'memory_conflict_resolution',now()))
            return self._review(c,u,review['id'])
