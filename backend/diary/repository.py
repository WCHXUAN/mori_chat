"""Diary persistence: whole-document text, memory/message links and revisions."""
import json
import uuid
from datetime import date, datetime, timezone, timedelta
from ..database import get_connection, db_day_memories, VersionConflict, day_memories_tx, memory_row, diary_timezone_tx
from ..temporal import local_instant, message_local
from ..memory.fingerprint import memories_fingerprint, canonical
from ..memory.repository import MemoryRepository


def now():
    return datetime.now(timezone.utc).isoformat()


class DiaryRepository:
    def __init__(self, db_path):
        self.db_path = db_path

    @staticmethod
    def _day_messages(c, u, day):
        prefixes = [(day + timedelta(days=i)).isoformat() for i in (-1, 0, 1)]
        rows = c.execute('''SELECT m.id,m.text,m.sent_at,m.local_sent_at,m.timezone FROM messages m
            JOIN users u ON m.user_id=u.id WHERE m.user_id=? AND m.role='user' AND u.is_active=1
            AND substr(m.sent_at,1,10) IN (?,?,?) ORDER BY m.sent_at,m.id''', (u, *prefixes))
        return [dict(r) for r in rows if date.fromisoformat(message_local(r)[:10]) == day
                and not r['id'].startswith('U_CORR_')]

    def get_day_messages(self, user_id, day):
        with get_connection(self.db_path) as c:
            return self._day_messages(c, user_id, day)

    def timezone_for_day(self,user_id,day=None):
        with get_connection(self.db_path) as c:
            return diary_timezone_tx(c,user_id,day)

    def get_day_memories(self, user_id, day):
        return db_day_memories(self.db_path, user_id, day.isoformat())

    @staticmethod
    def _fingerprint(c, u, day, diary_id=None, linked_ids=None):
        daily = day_memories_tx(c,u,day)
        if linked_ids is None:
            linked_ids = [r[0] for r in c.execute('SELECT memory_id FROM diary_memories WHERE user_id=? AND diary_id=?', (u, diary_id))] if diary_id else []
        linked = []
        for mid in linked_ids:
            r = c.execute('SELECT * FROM memories WHERE user_id=? AND id=?', (u, mid)).fetchone()
            if not r:
                raise VersionConflict('日記記憶不存在。')
            linked.append(memory_row(c,r))
        return memories_fingerprint(daily + linked)

    def fingerprint(self, user_id, day, diary_id=None):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN')
            if diary_id is None:
                old = self._read(c, user_id, 'entry_date', day.isoformat())
                diary_id = old['diary_id'] if old else None
            return self._fingerprint(c, user_id, day, diary_id)

    def _read(self, c, u, where, key):
        if where not in ('entry_date', 'diary_id'):
            raise ValueError('無效的日記查詢欄位。')
        r = c.execute(f'SELECT * FROM diaries WHERE user_id=? AND {where}=?', (u, key)).fetchone()
        if not r:
            return None
        d = dict(r)
        d['memory_ids'] = [r[0] for r in c.execute('SELECT memory_id FROM diary_memories WHERE user_id=? AND diary_id=? ORDER BY memory_id', (u, d['diary_id']))]
        d['message_ids'] = [r[0] for r in c.execute('SELECT message_id FROM diary_messages WHERE user_id=? AND diary_id=? ORDER BY message_id', (u, d['diary_id']))]
        return d

    def get(self, u, day):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN')
            return self._read(c, u, 'entry_date', day.isoformat())

    def get_by_id(self, u, mid):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN')
            return self._read(c, u, 'diary_id', mid)

    def get_linked_memories(self, u, mid):
        with get_connection(self.db_path) as c:
            return [memory_row(c,r) for r in c.execute('''SELECT m.* FROM memories m JOIN diary_memories d
                ON m.id=d.memory_id AND m.user_id=d.user_id WHERE d.user_id=? AND d.diary_id=? ORDER BY m.id''', (u, mid))]

    def get_linked_messages(self, u, mid):
        with get_connection(self.db_path) as c:
            return [dict(r) for r in c.execute('''SELECT m.id,m.role,m.text,m.sent_at,m.local_sent_at,m.timezone FROM messages m
                JOIN diary_messages d ON m.id=d.message_id AND m.user_id=d.user_id
                WHERE d.user_id=? AND d.diary_id=? ORDER BY m.sent_at,m.id''', (u, mid))]

    def history(self, u, mid):
        with get_connection(self.db_path) as c:
            return [dict(r) for r in c.execute('SELECT * FROM diary_history WHERE user_id=? AND diary_id=? ORDER BY revision DESC', (u, mid))]

    def _archive(self, c, d):
        c.execute('''INSERT INTO diary_history(user_id,diary_id,revision,title,content,memory_ids,generator,generated_at,archived_at,message_ids)
            VALUES (?,?,?,?,?,?,?,?,?,?)''',
            (d['user_id'], d['diary_id'], d['revision'], d['title'], d['content'], json.dumps(d['memory_ids']),
             d['generator'], d['generated_at'], now(), json.dumps(d['message_ids'])))

    @staticmethod
    def _verify_memories(c, u, memories):
        # Validate semantic fields and event identity, not derived retrieval scores.
        for memory in memories:
            row = c.execute('SELECT * FROM memories WHERE user_id=? AND id=?', (u, memory['id'])).fetchone()
            if not row:
                raise VersionConflict('記憶已移除。')
            actual = memory_row(c,row)
            if (canonical(actual) != canonical(memory)
                    or any(actual[k] != memory[k] for k in ('status', 'logical_id', 'version', 'recorded_at') if k in memory)):
                raise VersionConflict('記憶內容已變更，請重試。')

    def _verify_messages(self, c, u, day, messages):
        expected = {m['id']: (m['text'], m['sent_at'], message_local(m), m.get('timezone','Asia/Taipei')) for m in messages}
        actual = {m['id']: (m['text'], m['sent_at'], message_local(m), m.get('timezone','Asia/Taipei')) for m in self._day_messages(c, u, day)}
        if actual != expected:
            raise VersionConflict('生成或編輯期間聊天資料已變更。')

    def _links(self, c, u, d, ids, message_ids=()):
        for mid in ids:
            if not c.execute("SELECT 1 FROM memories WHERE user_id=? AND id=? AND status IN ('current','historical')", (u, mid)).fetchone():
                raise VersionConflict('記憶已變更。')
        for mid in message_ids:
            if not c.execute("SELECT 1 FROM messages WHERE user_id=? AND id=? AND role='user'", (u, mid)).fetchone():
                raise VersionConflict('聊天來源已變更。')
        c.execute('DELETE FROM diary_memories WHERE user_id=? AND diary_id=?', (u, d))
        c.execute('DELETE FROM diary_messages WHERE user_id=? AND diary_id=?', (u, d))
        c.executemany('INSERT INTO diary_memories VALUES (?,?,?)', [(u, d, m) for m in sorted(set(ids))])
        c.executemany('INSERT INTO diary_messages VALUES (?,?,?)', [(u, d, m) for m in sorted(set(message_ids))])

    def save(self, u, day, result, *, expected_revision, source_hash=None, context=None):
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            old = self._read(c, u, 'entry_date', day.isoformat())
            if (old['revision'] if old else 0) != expected_revision:
                raise VersionConflict('日記已變更。')
            if context is not None:
                self._verify_messages(c, u, day, context.messages)
                self._verify_memories(c, u, context.memories + context.background)
                if not set(result.memory_ids) <= {m['id'] for m in context.memories + context.background} or not set(result.message_ids) <= {m['id'] for m in context.messages}:
                    raise ValueError('日記來源超出生成素材。')
            mid = old['diary_id'] if old else 'DIARY_' + uuid.uuid4().hex
            t = now()
            actual_hash = self._fingerprint(c, u, day, linked_ids=result.memory_ids)
            if source_hash is not None and source_hash != actual_hash:
                raise VersionConflict('生成期間記憶內容已變更。')
            if old:
                self._archive(c, old)
            c.execute('''INSERT INTO diaries(diary_id,user_id,entry_date,title,content,revision,needs_refresh,generator,generated_at,updated_at,source_hash,timezone) VALUES (?,?,?,?,?,?,0,?,?,?,?,?)
                ON CONFLICT(diary_id,user_id) DO UPDATE SET title=excluded.title,content=excluded.content,
                revision=excluded.revision,needs_refresh=0,generator=excluded.generator,generated_at=excluded.generated_at,
                updated_at=excluded.updated_at,source_hash=excluded.source_hash''',
                (mid, u, day.isoformat(), result.title, result.content, expected_revision+1,
                 result.generator, t, t, actual_hash, diary_timezone_tx(c,u,day)))
            self._links(c, u, mid, result.memory_ids, result.message_ids)
            return self._read(c, u, 'diary_id', mid)

    def apply_edit(self, u, old, content, ops, plans, sources, *, daily, observed, context,
                   memory_repository: MemoryRepository):
        """Commit manual text, prepared memory API operations and source links atomically."""
        mid, day = old['diary_id'], date.fromisoformat(old['entry_date'])
        writes = [op for op in ops if 'fields' in op]
        if len(writes) != len(plans):
            raise ValueError('記憶變更計畫不完整。')
        with get_connection(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            if self._read(c, u, 'diary_id', mid) != old:
                raise VersionConflict('日記已變更。')
            self._verify_memories(c, u, observed)
            self._verify_messages(c, u, day, context.messages)
            if self._fingerprint(c, u, day, linked_ids=[]) != memories_fingerprint(daily):
                raise VersionConflict('編輯期間當日記憶已變更。')
            self._archive(c, old)
            revision = old['revision'] + 1
            # Stage the exact manual version before checking SourceRef('diary',...). It
            # remains invisible to other transactions until everything succeeds.
            c.execute("UPDATE diaries SET content=?,revision=?,generator='manual',updated_at=?,needs_refresh=0 WHERE user_id=? AND diary_id=?",
                      (content, revision, now(), u, mid))
            # Stamp all newly inserted memories at transaction time. Update only
            # the projected rows created by this batch, never existing snapshots.
            new_ids={p.candidate['id'] for p in plans if p.rejection is None and not p.duplicates}
            stamp=now()
            for plan in plans:
                if plan.candidate['id'] in new_ids: plan.candidate['recorded_at']=stamp
                for row in plan.current:
                    if row['id'] in new_ids: row['recorded_at']=stamp
            for row in context.memories+context.background:
                if row['id'] in new_ids: row['recorded_at']=stamp
            changes = []
            for op, plan in zip(writes, plans):
                result = memory_repository.commit_prepared(c, u, plan, exclude_diary_id=mid)
                changes.append(dict(action=op['action'], memory_id=op.get('memory_id'),
                                    new_memory_id=result.memory_id, reason=result.reason or op['reason'],
                                    status=result.status, review_id=result.review_id))
            # Source matcher decides links, not the editor's speculative link/unlink plan.
            self._verify_memories(c, u, context.memories + context.background)
            if not set(sources.memory_ids) <= {m['id'] for m in context.memories + context.background} or not set(sources.message_ids) <= {m['id'] for m in context.messages}:
                raise ValueError('編輯後的來源超出素材。')
            self._links(c, u, mid, sources.memory_ids, sources.message_ids)
            old_ids, new_ids = set(old['memory_ids']), set(sources.memory_ids)
            for key in sorted(old_ids - new_ids):
                changes.append(dict(action='unlink', memory_id=key, new_memory_id=None,
                                    status='unlinked', reason='新版正文不再由此記憶支持。', review_id=None))
            for key in sorted(new_ids - old_ids):
                changes.append(dict(action='link', memory_id=key, new_memory_id=None,
                                    status='linked', reason='新版正文由此記憶支持。', review_id=None))
            fp = self._fingerprint(c, u, day, mid)
            c.execute('UPDATE diaries SET source_hash=? WHERE user_id=? AND diary_id=?', (fp, u, mid))
            c.execute('INSERT INTO revisions VALUES (?,?,?,?,?,?)', (u, 'DIARY_EDIT_'+uuid.uuid4().hex,
                json.dumps(old, ensure_ascii=False), json.dumps({'content':content,'operations':changes,
                'memory_ids':sources.memory_ids,'message_ids':sources.message_ids}, ensure_ascii=False), 'diary_edit', now()))
            return dict(self._read(c, u, 'diary_id', mid), memory_changes=changes, state='edited')
