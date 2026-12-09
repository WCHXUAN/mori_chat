"""Rule scoring with optional human or model semantic labels."""
import argparse,json,unicodedata
from collections import defaultdict,Counter
from pathlib import Path
from backend.memory.event_time import validate_fields
from backend.memory.fingerprint import canonical

def norm(text):
    return ''.join(c for c in unicodedata.normalize('NFKC',text) if not c.isspace() and not unicodedata.category(c).startswith('P'))
def key(r):return f"{r['experiment']}/{r['group']}/{r['case']}/{r['repeat']}"
def ratio(a,b):return a/b if b else None

def matches(row,g):
    f=g['fields']
    return (row['kind']==f['kind'] and norm(row['content']) in {norm(x) for x in [f['content'],*g['aliases']]} and
            row.get('event_time')==validate_fields(f)['event_time'])

def c_score(r,labels):
    gold=r['gold']['gold'];rows=[x for x in r['rows'] if x['status']=='current'];used=set();tp=0;bad=0;per_kind=Counter();manual=Counter()
    for row in rows:
        annotation=labels.get((key(r),row['id']))
        if annotation is not None:
            selected=annotation.get('gold_keys')
            if selected is None:selected=[annotation.get('gold_key')]
            if not isinstance(selected,list) or any(x is not None and x not in {g['key'] for g in gold} for x in selected):raise ValueError(f'invalid gold_keys for {key(r)}/{row["id"]}')
            hits=[g['key'] for g in gold if g['key'] in selected and row['kind']==g['fields']['kind'] and row.get('event_time')==validate_fields(g['fields'])['event_time']] if 'gold_keys' in annotation or 'gold_key' in annotation else [g['key'] for g in gold if matches(row,g)]
        else:hits=[g['key'] for g in gold if matches(row,g)]
        hit=next((h for h in hits if h not in used),None)
        per_kind[row['kind']+'_pred']+=1
        if hit is not None:used.add(hit);tp+=1;per_kind[row['kind']+'_tp']+=1
        if annotation is not None:
            for field in ('unsupported','trivial'):
                if type(annotation.get(field)) is bool:manual[field+'_labeled']+=1;manual[field+'_count']+=int(annotation[field])
        if 'any' in r['gold']['forbidden'] or row['kind'] in r['gold']['forbidden']:bad+=1
    for g in gold:per_kind[g['fields']['kind']+'_gold']+=1
    return dict(**per_kind,**manual,tp=tp,fp=len(rows)-tp,fn=len(gold)-tp,forbidden=bad,rows=len(rows),skip_correct=int(not gold and not rows),skip_cases=int(not gold),exact_case=int(tp==len(rows)==len(gold)),unsupported_rejected=r['summary']['rejections'].get('unsupported',0),classification_cases=int(bool(r['gold']['forbidden'])),classification_violation=int(bad>0))

def designed_score(r,labels):
    """Target-only recall: the source headings are not exhaustive memory annotations.

    Nonmatching rows may be useful events or other valid memories. Count them,
    but do not call them false positives. A combined row may cover two gold facts.
    """
    case=r['gold'];gold=case['gold'];rows=[x for x in r['rows'] if x['status']=='current']
    matched=set();matched_rows=0;manual=Counter()
    for row in rows:
        annotation=labels.get((key(r),row['id']))
        if annotation is not None:
            selected=annotation.get('gold_keys')
            if selected is None and 'gold_key' in annotation:selected=[annotation['gold_key']]
            if selected is not None:
                if not isinstance(selected,list) or any(x is not None and x not in {g['key'] for g in gold} for x in selected):
                    raise ValueError(f'invalid gold_keys for {key(r)}/{row["id"]}')
                hits={g['key'] for g in gold if g['key'] in selected and row['kind']==g['fields']['kind'] and row.get('event_time')==validate_fields(g['fields'])['event_time']}
            else:hits={g['key'] for g in gold if matches(row,g)}
            for field in ('unsupported','trivial'):
                if type(annotation.get(field)) is bool:
                    manual[field+'_labeled']+=1;manual[field+'_count']+=int(annotation[field])
        else:hits={g['key'] for g in gold if matches(row,g)}
        if hits:matched_rows+=1;matched.update(hits)
    return dict(**manual, target_gold=len(gold),target_matched=len(matched),
                full_background=int(len(matched)==len(gold)),
                partial_background=int(0<len(matched)<len(gold)),
                no_background=int(not matched), current_rows=len(rows),
                matched_rows=matched_rows, unmatched_current_rows=len(rows)-matched_rows,
                status_rows=sum(x['kind']=='status' for x in rows),
                event_rows=sum(x['kind']=='event' for x in rows),
                unsupported_rejected=r['summary']['rejections'].get('unsupported',0))


def designed_report(records,labels):
    groups=defaultdict(Counter);by_expression=defaultdict(Counter);details=[]
    for r in records:
        case=r['gold'];expression=case['expression']
        counters=(groups[r['group']],by_expression[(r['group'],expression)])
        for g in counters:
            g['runs']+=1;g['target_gold_all_runs']+=len(case['gold'])
            g['gold_review_flagged']+=int(bool(case.get('gold_review_note')))
            g['calls']+=len(r['calls']);g['seconds']+=sum(x['seconds'] for x in r['calls'])
            for call in r['calls']:
                for name in ('prompt_tokens','completion_tokens'):
                    if call.get(name) is not None:g[name]+=call[name];g[name+'_reported']+=1
        detail=dict(run=key(r),dataset='designed',background_id=case['background_id'],background=case['background'],expression=expression,dialogue_index=case['dialogue_index'],gold_review_note=case.get('gold_review_note'))
        if r.get('error'):
            for g in counters:g['errors']+=1
            details.append(dict(detail,error=r['error']));continue
        metrics=designed_score(r,labels)
        for g in counters:
            g['completed']+=1;g.update(metrics)
            for i,probe in enumerate(r.get('probes',[])):
                g['probe_count']+=1
                if probe.get('error'):g['probe_errors']+=1;continue
                a=labels.get((key(r),f'probe:{i}'),{})
                if type(a.get('correct')) is bool:g['probe_labeled']+=1;g['probe_correct']+=int(a['correct'])
        details.append(dict(detail,**metrics))
    def finish(g):
        d=dict(g);d.update(completed=g['completed'],errors=g['errors'],
            error_rate=ratio(g['errors'],g['runs']),
            target_recall=ratio(g['target_matched'],g['target_gold']),
            target_recall_all_runs=ratio(g['target_matched'],g['target_gold_all_runs']),
            full_background_rate=ratio(g['full_background'],g['completed']),
            full_background_rate_all_runs=ratio(g['full_background'],g['runs']),
            answer_accuracy=ratio(g['probe_correct'],g['probe_labeled']),
            probe_count=g['probe_count'],probe_labeled=g['probe_labeled'])
        for field in ('unsupported','trivial'):
            d[field+'_rate_labeled']=ratio(g[field+'_count'],g[field+'_labeled']);d[field+'_labeled']=g[field+'_labeled']
        for t in ('prompt_tokens','completion_tokens'):
            d[t]=g[t] if g[t+'_reported']==g['calls'] and g['calls'] else None
            d[t+'_reported']=g[t+'_reported']
        # Deliberately no precision, FP, or F1: headings are target-only labels.
        return d
    return ({name:finish(g) for name,g in sorted(groups.items())},
            {name:{expr:finish(g) for (group,expr),g in sorted(by_expression.items()) if group==name} for name in sorted(groups)},details)

def d_score(r):
    rows={x['id']:x for x in r['rows']}; old=rows[r['old_id']];other=rows[r['distractor_id']];rel=r['gold']['relation'];result=r['outcome'];new=rows.get(result['memory_id']); expected={'correction':'corrected','update':'updated','duplicate':'duplicate','conflict':'conflict','independent':'added'}[rel]
    expected_old={'correction':'corrected','update':'historical'}.get(rel,'current')
    expected_new='pending' if rel=='conflict' else 'current'
    new_ok=bool(new and new['status']==expected_new and canonical(new)==canonical(validate_fields(r['gold']['new'])))
    linked=bool(new and new['logical_id']==old['logical_id'] and new['version']==old['version']+1)
    correct=result['status']==expected and old['status']==expected_old and new_ok and (linked if rel in ('correction','update') else True) and (result['memory_id']==old['id'] if rel=='duplicate' else True)
    # Explicit conflicts should be deferred, not silently treated as true. For correction/update
    # a review is safe but not yet a successful automatic change.
    safe=correct or (rel in ('correction','update') and result['status']=='conflict' and old['status']=='current' and new is not None and new['status']=='pending')
    stale=int(rel in ('correction','update') and old['status']=='current')
    return dict(correct=int(correct),safe=int(safe),correction_cases=int(rel=='correction'),correct_correction=int(rel=='correction' and correct),update_cases=int(rel=='update'),correct_update=int(rel=='update' and correct),conflict_cases=int(rel=='conflict'),correct_conflict=int(rel=='conflict' and correct),duplicate_cases=int(rel=='duplicate'),correct_duplicate=int(rel=='duplicate' and correct),historical_cases=int(rel=='update'),historical_retained=int(rel=='update' and old['status']=='historical'),correction_leakage=int(rel=='correction' and old['status']!='corrected'),stale=stale,change_cases=int(rel in ('correction','update')),unrelated_retained=int(other['status']=='current' and other['content']=='使用者喜歡閱讀小說'),review_cases=int(r['reviews']>0),open_reviews=r['reviews'],residual_conflict=int(rel in ('correction','update','conflict') and old['status']=='current' and new is not None and new['status']=='current' and old['id']!=new['id']),current_rows=sum(x['status']=='current' for x in rows.values()))

def report(records,labels=None):
    labels=labels or {};groups=defaultdict(Counter);details=[]
    designed=[r for r in records if r['experiment']=='C' and r['gold'].get('gold_scope')=='target_only']
    for r in records:
        if r['experiment']=='C' and r['gold'].get('gold_scope')=='target_only':continue
        g=groups[r['group']];g['runs']+=1;g['calls']+=len(r['calls']);g['seconds']+=sum(x['seconds'] for x in r['calls'])
        for call in r['calls']:
            for name in ('prompt_tokens','completion_tokens'):
                if call.get(name) is not None:g[name]+=call[name];g[name+'_reported']+=1
        if r.get('error'):g['errors']+=1;details.append(dict(run=key(r),error=r['error']));continue
        g['completed']+=1
        for i,probe in enumerate(r.get('probes',[])):
            g['probe_count']+=1
            if probe.get('error'):g['probe_errors']+=1;continue
            a=labels.get((key(r),f'probe:{i}'),{})
            if type(a.get('correct')) is bool:g['probe_labeled']+=1;g['probe_correct']+=int(a['correct'])
        metrics=(c_score(r,labels) if r['experiment']=='C' else d_score(r));g.update(metrics);details.append(dict(run=key(r),**metrics))
    output={}
    for name,g in sorted(groups.items()):
        d=dict(g);n=g['completed'];d['error_rate']=ratio(g['errors'],g['runs']);d['errors']=g['errors'];d['completed']=n
        d['answer_accuracy']=ratio(g['probe_correct'],g['probe_labeled']);d['probe_labeled']=g['probe_labeled'];d['probe_count']=g['probe_count']
        for t in ('prompt_tokens','completion_tokens'):
            d[t]=g[t] if g[t+'_reported']==g['calls'] and g['calls'] else None
            d[t+'_reported']=g[t+'_reported']
        if name.startswith('C'):
            d.update(precision=ratio(g['tp'],g['tp']+g['fp']),recall=ratio(g['tp'],g['tp']+g['fn']),f1=ratio(2*g['tp'],2*g['tp']+g['fp']+g['fn']),skip_accuracy=ratio(g['skip_correct'],g['skip_cases']),forbidden_rate=ratio(g['forbidden'],g['rows']),exact_case_accuracy=ratio(g['exact_case'],n))
            for kind in ('status','event'):
                d[kind+'_precision']=ratio(g[kind+'_tp'],g[kind+'_pred']);d[kind+'_recall']=ratio(g[kind+'_tp'],g[kind+'_gold'])
            for field in ('unsupported','trivial'):
                d[field+'_rate_labeled']=ratio(g[field+'_count'],g[field+'_labeled']);d[field+'_labeled']=g[field+'_labeled']
        else:
            d['residual_conflict_rate']=ratio(g['residual_conflict'],g['change_cases']+g['conflict_cases'])
            for metric,num,den in [('accuracy','correct','completed'),('safe_rate','safe','completed'),('correction_accuracy','correct_correction','correction_cases'),('update_accuracy','correct_update','update_cases'),('conflict_accuracy','correct_conflict','conflict_cases'),('duplicate_accuracy','correct_duplicate','duplicate_cases'),('historical_retention','historical_retained','historical_cases'),('correction_leakage_rate','correction_leakage','correction_cases'),('stale_rate','stale','change_cases'),('unrelated_retention','unrelated_retained','completed'),('review_rate','review_cases','completed')]:d[metric]=ratio(g[num],g[den])
        output[name]=d
    design_groups,design_by_expression,design_details=designed_report(designed,labels)
    return dict(groups=output,designed_groups=design_groups,designed_by_expression=design_by_expression,details=details+design_details,scoring='pilot: strict text aliases + exact event rule; designed: target-only recall, no automatic false positives for extra memories; human overrides if supplied',smoke=any(r['provider']=='smoke' for r in records))

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('input',type=Path);p.add_argument('--output',type=Path);p.add_argument('--labels',type=Path);p.add_argument('--label-template',type=Path)
    p.add_argument('--judge-provider',choices=['openrouter','groq','openai','gemini','ollama','compatible']);p.add_argument('--judge-model');p.add_argument('--judge-cache',type=Path);p.add_argument('--judge-labels',type=Path);p.add_argument('--judge-interval',type=float,default=0);p.add_argument('--judge-openrouter-provider');a=p.parse_args()
    if bool(a.judge_provider)!=bool(a.judge_model):p.error('--judge-provider and --judge-model must be supplied together')
    if a.judge_openrouter_provider and a.judge_provider!='openrouter':p.error('judge routing requires openrouter')
    if a.judge_interval<0:p.error('negative judge interval')
    if not a.judge_provider and (a.judge_cache or a.judge_labels or a.judge_interval):p.error('judge options require --judge-provider and --judge-model')
    paths=[a.input,a.output,a.labels,a.label_template]
    if a.judge_provider:paths.extend([a.judge_cache or a.input.with_suffix('.judge-cache.jsonl'),a.judge_labels or a.input.with_suffix('.judge-labels.jsonl')])
    resolved=[x.resolve() for x in paths if x is not None]
    if len(resolved)!=len(set(resolved)):p.error('input, label, cache and output files must be distinct')
    records=[json.loads(x) for x in a.input.read_text(encoding='utf-8').splitlines() if x.strip()];labels={}
    if not records:p.error('empty results')
    if len({json.dumps(r.get('config'),sort_keys=True) for r in records})!=1:p.error('mixed run configurations; score separately')
    if len({key(r) for r in records})!=len(records):p.error('duplicate run keys')
    if a.labels:
        for line in a.labels.read_text(encoding='utf-8').splitlines():
            x=json.loads(line)
            if 'memory_id' in x and any(k in x for k in ('gold_key','gold_keys','unsupported','trivial')):labels[(x['run'],x['memory_id'])]=x
            if 'probe_index' in x and type(x.get('correct')) is bool:labels[(x['run'],f"probe:{x['probe_index']}")]=x
    if a.label_template:
        with a.label_template.open('x',encoding='utf-8') as out:
            for r in records:
                if r.get('error'):continue
                for i,probe in enumerate(r.get('probes',[])):
                    if not probe.get('error'):out.write(json.dumps(dict(run=key(r),probe_index=i,**probe),ensure_ascii=False)+'\n')
                if r['experiment']!='C':continue
                for row in r['rows']:
                    if row['status']=='current':
                        data=dict(run=key(r),memory_id=row['id'],candidate=row,expected=r['gold']['gold'],source=r['gold']['target'],context=r['gold']['history'])
                        if r['gold'].get('gold_scope')=='target_only':data.update(background=r['gold']['background'],gold_scope='target_only',expression=r['gold']['expression'],gold_review_note=r['gold'].get('gold_review_note'))
                        out.write(json.dumps(data,ensure_ascii=False)+'\n')
    judge_stats=None
    baseline=report(records,labels) if a.judge_provider else None
    if a.judge_provider:
        from .model_judge import evaluate
        cache=a.judge_cache or a.input.with_suffix('.judge-cache.jsonl')
        generated,judge_stats=evaluate(records,labels,provider=a.judge_provider,model=a.judge_model,cache_path=cache,interval=a.judge_interval,openrouter_provider=a.judge_openrouter_provider)
        labels.update(generated)
        dest=a.judge_labels or a.input.with_suffix('.judge-labels.jsonl')
        dest.write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in labels.values()),encoding='utf-8')
    result=report(records,labels)
    if judge_stats is not None:
        result['judge']=judge_stats
        result['baseline_groups']=baseline['groups']
        result['baseline_designed_groups']=baseline['designed_groups']
        result['baseline_designed_by_expression']=baseline['designed_by_expression']
        result['scoring']+='; model semantic labels with human priority; D structural scores unchanged'
    if a.output:a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('SMOKE — NOT RESEARCH RESULTS' if result['smoke'] else 'LIVE MODEL RESULTS')
    for group,metrics in result['groups'].items():
        print(group, ' '.join(f'{k}={v:.3f}' if isinstance(v,float) else f'{k}={v}' for k,v in metrics.items() if k in ('runs','completed','errors','precision','recall','f1','accuracy','safe_rate','review_rate','calls','prompt_tokens','completion_tokens','answer_accuracy')))
    for group,metrics in result['designed_groups'].items():
        print(group+' [designed]', ' '.join(f'{k}={v:.3f}' if isinstance(v,float) else f'{k}={v}' for k,v in metrics.items() if k in ('runs','completed','errors','target_recall','target_recall_all_runs','full_background_rate','unmatched_current_rows','calls','prompt_tokens','completion_tokens','answer_accuracy')))
        for expression,m in result['designed_by_expression'][group].items():
            print('  '+expression, f"runs={m['runs']} target_recall={m['target_recall']} full_background_rate={m['full_background_rate']}")
if __name__=='__main__':main()
