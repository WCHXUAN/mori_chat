"""Diary use cases. LLM and embedding calls occur before repository writes."""
import logging
from datetime import date, datetime
from ..temporal import TAIPEI, local_instant
from ..database import db_get_memories_by_ids, db_user_message_times, get_connection
from ..memory.pipeline import run_extraction_batch
from ..memory.retrieval import hybrid_search
from ..memory.fingerprint import memories_fingerprint
from ..memory.repository import MemoryRepository
from ..memory.service import MemoryService
from .models import DiaryContext, DiaryError
from .repository import DiaryRepository
from .generator import DiaryGenerator, GENERATORS, PROMPT_VERSION
from .editor import DiaryEditor

logger = logging.getLogger(__name__)


def parse_day(value, timezone_name="Asia/Taipei"):
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo(timezone_name)).date()
    day = date.fromisoformat(value) if value else today
    if day > today:
        raise ValueError('不能生成未來日記。')
    return day


class DiaryService:
    def __init__(self, repository, generator, *, editor=None, extractor=None, memory_service=None):
        self.repository = repository
        self.generator = generator
        self.editor = editor
        self.extractor = extractor
        self.memory_service = memory_service or MemoryService(MemoryRepository(repository.db_path), generator.complete)

    def related(self, u, day, query, exclude):
        if not query.strip():
            return []
        hits = hybrid_search(self.repository.db_path, query[:1000], mode='at_date',
                             query_date=day.isoformat(), user_id=u, top_k=10, allow_mock=False, timezone_name=self.repository.timezone_for_day(u,day))
        ids = [h['id'] for h in hits if h['id'] not in exclude and h.get('eligible')
               and h.get('status') in ('current', 'historical')]
        return [m for m in db_get_memories_by_ids(self.repository.db_path, u, ids)
                if m['status'] in ('current', 'historical')]

    def generate_diary(self, u, day_str=None, *, retry=False):
        repo = self.repository
        day = parse_day(day_str,repo.timezone_for_day(u,day_str))
        old = repo.get(u, day)
        if old and old['generator'] == 'manual':
            return dict(old, state='manual')
        messages = repo.get_day_messages(u, day)
        if messages:
            summary = run_extraction_batch(repo.db_path, u, extractor=self.extractor,
                message_ids=[m['id'] for m in messages], retry=retry, memory_service=self.memory_service)
            if summary.get('error'):
                raise DiaryError('記憶擷取尚未完成：'+summary['error'], 503)
        memories = repo.get_day_memories(u, day)
        fp = repo.fingerprint(u, day)
        if old and old['generator'] in GENERATORS and old['source_hash'] == fp:
            return dict(old, state='cached')
        try:
            background = self.related(u, day, ' '.join(m['text'] for m in messages),
                                      {m['id'] for m in memories})
        except Exception:
            logger.exception('日記背景記憶檢索失敗。')
            background = []
        context = DiaryContext(day, memories, background, messages, repo.timezone_for_day(u,day))
        result = self.generator.generate(context)
        if not result.content:
            return dict(old or {}, state='empty')
        # Fingerprint intentionally includes all daily memories (not just links),
        # so adding a new daily memory can invalidate an older diary.
        baseline = memories_fingerprint(memories + [m for m in background if m['id'] in result.memory_ids])
        saved = repo.save(u, day, result, expected_revision=old['revision'] if old else 0,
                          source_hash=baseline, context=context)
        return dict(saved, state='generated')

    def edit_diary(self, user_id, diary_id, new_content, *, expected_revision=None):
        if not isinstance(new_content, str):
            raise ValueError('日記內容必須為文字。')
        if self.editor is None:
            raise DiaryError('尚未設定 DiaryEditor。', 503)
        repo = self.repository
        old = repo.get_by_id(user_id, diary_id)
        if not old:
            raise DiaryError('找不到日記。', 404)
        if expected_revision is not None and old['revision'] != expected_revision:
            raise DiaryError('日記已更新，請重新載入。', 409)
        if old['content'] == new_content:
            return dict(old, state='unchanged', memory_changes=[])
        day = date.fromisoformat(old['entry_date'])
        linked = repo.get_linked_memories(user_id, diary_id)
        daily = repo.get_day_memories(user_id, day)
        messages = repo.get_day_messages(user_id, day)
        related = self.related(user_id, day, new_content, {m['id'] for m in linked})
        ops = self.editor.analyze(old, linked, related, new_content)
        writes = [op for op in ops if 'fields' in op]
        plans, projected = self.memory_service.prepare_diary_additions(
            user_id, diary_id, old['revision']+1, old['entry_date'], new_content, writes, timezone_name=old['timezone'],before_content=old['content'])

        # Only a current/historical memory may support a final diary. New
        # unresolved candidates stay pending, and explicitly contradicted old
        # memories must not be linked back by the source matcher.
        excluded = {op['memory_id'] for op in ops if op['action'] in ('update', 'delete')}
        projected_by_id = {m['id']: m for m in projected}
        new_candidates = []
        for plan in plans:
            if plan.rejection is None and not plan.conflicts:
                mid = plan.duplicates[0] if plan.duplicates else plan.candidate['id']
                if mid in projected_by_id: new_candidates.append(projected_by_id[mid])

        excluded |= {mid for plan in plans for mid in plan.replacements}

        def usable(rows):
            return [m for m in rows if m['id'] not in excluded and m['status'] in ('current', 'historical')]

        context = DiaryContext(day, usable(daily), usable(linked+related+new_candidates), messages, old['timezone'])
        sources = self.generator.source_matcher.match(context, new_content)
        # Newly planned rows do not exist yet. All existing candidate snapshots
        # must still agree when the transaction begins.
        new_ids = {p.candidate['id'] for p in plans if p.rejection is None and not p.conflicts and not p.duplicates}
        observed = linked+daily+related+[m for m in new_candidates if m['id'] not in new_ids]
        return repo.apply_edit(user_id, old, new_content, ops, plans, sources,
            daily=daily, observed=observed, context=context, memory_repository=self.memory_service.repository)


def saved_diary(db_path, user_id, day_str, **kwargs):
    repo = DiaryRepository(db_path)
    day = parse_day(day_str,repo.timezone_for_day(user_id,day_str))
    d = repo.get(user_id, day)
    fp = repo.fingerprint(user_id, day)
    generation_key = PROMPT_VERSION+':'+fp
    if not d:
        return {'status':'ok','entry_date':day.isoformat(),'title':'我的日記','content':'','revision':0,
                'memory_ids':[],'message_ids':[],'memories':[],'messages':[],'history':[],
                'needs_generation':bool(repo.get_day_messages(user_id, day) or repo.get_day_memories(user_id, day)),
                'generation_key':generation_key}
    stale = d['source_hash'] != fp
    outdated_attribution = d['generator'] not in GENERATORS and d['generator'] != 'manual'
    return dict(d, status='ok', memories=repo.get_linked_memories(user_id, d['diary_id']),
                messages=repo.get_linked_messages(user_id, d['diary_id']), history=repo.history(user_id, d['diary_id']),
                needs_generation=(stale or outdated_attribution) and d['generator']!='manual',
                needs_refresh=stale, generation_key=generation_key)


def list_dates(db_path, user_id, month=None):
    counts = {}
    for t in db_user_message_times(db_path, user_id):
        k = date.fromisoformat(t[:10]).isoformat()
        counts[k] = counts.get(k, 0)+1
    with get_connection(db_path) as c:
        entries = {r['entry_date']:dict(r) for r in c.execute('SELECT * FROM diaries WHERE user_id=?', (user_id,))}
    return [{'date':k,'has_diary':k in entries,'user_messages':counts.get(k,0),'title':entries.get(k,{}).get('title')}
            for k in sorted(counts.keys()|entries.keys(), reverse=True) if not month or k.startswith(month)]


def read_diary(db_path, user_id, day_str=None, *, complete, extractor=None, retry=False, **kwargs):
    return DiaryService(DiaryRepository(db_path), DiaryGenerator(complete), extractor=extractor).generate_diary(user_id, day_str, retry=retry)


def edit_diary(db_path, user_id, diary_id, content, revision, *, complete):
    return DiaryService(DiaryRepository(db_path), DiaryGenerator(complete), editor=DiaryEditor(complete)).edit_diary(user_id, diary_id, content, expected_revision=revision)
