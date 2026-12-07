# -*- coding: utf-8 -*-
"""BM25 / cosine / RRF retrieval with explicit event dates and version modes."""

import json
import math
from datetime import datetime
from collections import Counter
from typing import List, Dict, Any, Optional
from backend.database import db_fetch_memory_search_rows
from .embedding import tokenize_chinese, safe_embedding, tokenization_version
from backend.temporal import reference_time


def cosine_similarity(v1: List[float], v2: List[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    norm = math.sqrt(sum(a * a for a in v1)) * math.sqrt(sum(b * b for b in v2))
    return max(-1.0, min(1.0, dot / norm)) if norm else 0.0


def check_recurrence_match(db_path,user_id,memory_id,query_date):
    from backend.database import db_get_memory
    from .event_time import matches_day
    m=db_get_memory(db_path,user_id,memory_id)
    return bool(m and m['kind']=='event' and matches_day(m['event_time'],query_date))


def rank_vectors(query_record,rows,*,top_k=None,min_similarity=None,strict=False):
    from .models import MemoryValidationError
    def vector(row):
        v=json.loads(row['vector_json'])
        if not isinstance(v,list) or not v or len(v)!=row['dimension'] or not any(v) or any(type(x) not in (int,float) or not math.isfinite(x) for x in v): raise ValueError('invalid vector')
        return v
    try:
        q=vector(query_record); model=query_record['embedding_model']
        if not model or model=='none': raise ValueError('embedding unavailable')
    except (ValueError,TypeError,KeyError) as exc:
        if strict: raise MemoryValidationError('無效查詢向量。') from exc
        return []
    if top_k is not None and (type(top_k) is not int or top_k < 0):
        raise ValueError("top_k 必須為非負整數。")
    ranked=[]
    for r in rows:
        try:
            v=vector(r)
            if r['embedding_model']!=model or len(v)!=len(q): raise ValueError('embedding mismatch')
        except (ValueError,TypeError,KeyError) as exc:
            if strict: raise MemoryValidationError('向量不相容，請重建索引。') from exc
            continue
        score=cosine_similarity(q,v)
        if min_similarity is None or score>min_similarity: ranked.append(dict(r,cosine=score))
    return sorted(ranked,key=lambda r:(-r['cosine'],r['id']))[:top_k]

def hybrid_search(
    db_path: str,
    query_text: str,
    mode: str = "current",
    query_date: str | None = None,
    top_k: int = 5,
    user_id: str = "",
    ranking: str = "rrf",
    allow_mock: bool = True,
    timezone_name: str = "Asia/Taipei",
) -> List[Dict[str, Any]]:
    """
    執行 BM25 + 向量搜尋 + RRF 融合，並依 mode (current / at_date / original / revision_history) 與 query_date 篩選有效記憶版本
    """
    if type(top_k) is not int or top_k < 0:
        raise ValueError("top_k 必須為非負整數。")
    if top_k == 0:
        return []
    if not user_id:
        raise ValueError("缺少登入使用者識別。")
    from zoneinfo import ZoneInfo
    from datetime import date
    calendar_day = date.fromisoformat(query_date).isoformat() if query_date else datetime.now(ZoneInfo(timezone_name)).date().isoformat()
    if mode not in ("current", "at_date", "original", "revision_history") or ranking not in ("rrf", "bm25", "vector"):
        raise ValueError("無效的檢索模式。")
    q_tokens = set(tokenize_chinese(query_text)) if ranking != "vector" else set()
    rows = db_fetch_memory_search_rows(db_path, user_id)
    if not rows or not query_text.strip():
            return []
    # 向量失敗採 BM25，產品呼叫另外排除僅供測試的假向量。
    q_vec, q_model = safe_embedding(query_text) if ranking != "bm25" else ([], "none")
    if not allow_mock and q_model.startswith("mock"):
        q_vec = []

    docs = []
    for r in rows:
        d = dict(r)
        d["tokens"] = ((json.loads(d["tokens_json"]) if d["prep_version"] == tokenization_version()
                       else tokenize_chinese(d["search_text"])) if ranking != "vector" else [])

        docs.append(d)

    # 先檢查有效版本，避免舊版擠占任一路的前 20 筆。
    versions = {}
    for d in docs:
        if d["status"] != "corrected":
            versions[d["logical_id"]] = min(versions.get(d["logical_id"], d["version"]), d["version"])
    def eligible(d):
        from .event_time import matches_day
        if d['status']=='pending': return False
        if mode=='revision_history': return True
        if d['status']=='corrected': return False
        if mode=='original': return d['version']==versions.get(d['logical_id'])
        if mode=='at_date':
            return d['status']=='current' and (d['kind']=='status' or matches_day(d['event_time'],calendar_day,timezone_name))
        return d['status']=='current'

    docs = [d for d in docs if eligible(d)]
    if not docs:
        return []

    N = len(docs)
    avgdl = sum(len(d["tokens"]) for d in docs) / max(1, N)
    k1, b = 1.5, 0.75
    frequencies = Counter(token for d in docs for token in set(d["tokens"]))

    for d in docs:
        bm25_score = 0.0
        for qt in q_tokens:
            df = frequencies[qt]
            idf = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
            tf = d["tokens"].count(qt)
            if tf > 0:
                denom = tf + k1 * (1.0 - b + b * (len(d["tokens"]) / max(1.0, avgdl)))
                bm25_score += idf * ((tf * (k1 + 1.0)) / denom)
        d["bm25"] = round(max(0.0, bm25_score), 4)
        d['cosine']=0.0
    if q_vec:
        scores={r['id']:r['cosine'] for r in rank_vectors(dict(vector_json=json.dumps(q_vec),dimension=len(q_vec),embedding_model=q_model),docs)}
        for d in docs: d['cosine']=scores.get(d['id'],0.0)

    # 兩路各取前 20 筆計算名次
    for d in docs:
        d.update(bm25_rank=None, vec_rank=None, rrf_score=0.0, eligible=True)
    bm25_sorted = sorted((d for d in docs if d["bm25"] > 0), key=lambda x: (-x["bm25"], x["id"]))
    for idx, d in enumerate(bm25_sorted):
        d["bm25_rank"] = idx + 1

    semantic_floor = 0.0 if q_model.startswith("mock") else 0.35
    vec_sorted = sorted((d for d in docs if d["cosine"] > semantic_floor),
                        key=lambda x: (-x["cosine"], x["id"]))
    for idx, d in enumerate(vec_sorted):
        # 沒有可比較向量（cosine=0）的記憶不參與向量排名，避免以 id 排序製造假名次
        d["vec_rank"] = idx + 1

    # RRF 排名倒數加總：score(m) = Σ 1/(60 + rank(m))
    for d in docs:
        rrf = 0.0
        if ranking != "vector" and d["bm25_rank"] and d["bm25_rank"] <= 20:
            rrf += 1.0 / (60.0 + d["bm25_rank"])
        if ranking != "bm25" and d["vec_rank"] and d["vec_rank"] <= 20:
            rrf += 1.0 / (60.0 + d["vec_rank"])
        d["rrf_score"] = round(rrf, 5)

        for key in ("tokens", "vec", "tokens_json", "vector_json"):
            d.pop(key,None)
    ranked = sorted(
        (d for d in docs if d["rrf_score"] > 0),
        key=lambda d: (-d["rrf_score"], d["id"])
    )

    if mode == "revision_history":
        families = list(
            dict.fromkeys(d["logical_id"] for d in ranked)
        )[:top_k]

        return [
            d
            for logical_id in families
            for d in sorted(
                (x for x in docs if x["logical_id"] == logical_id),
                key=lambda x: x["version"]
            )
        ]

    return ranked[:top_k]
