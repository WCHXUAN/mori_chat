# -*- coding: utf-8 -*-
"""
混合檢索模組 (對應提案「貳、一、(六) 有效期間與歷史保留」與「(七) 混合檢索與自然聊天回應」)
實作：
- BM25 詞彙排名 (k1 = 1.5, b = 0.75, IDF = log(1 + (N - df + 0.5)/(df + 0.5)))
- Embedding 餘弦相似度排名
- RRF (Reciprocal Rank Fusion) 倒數排名融合：score(m) = Σ 1 / (60 + rank(m))
- 時間有效期間 [valid_from, valid_to) 左閉右開區間核對與 status='corrected' 排除
- memory_recurrences 重複型事件週期規則核對
"""

import json
import math
from datetime import datetime
from collections import Counter
from typing import List, Dict, Any, Optional
from backend.database import db_fetch_memory_search_rows, db_fetch_recurrences
from .embedding import tokenize_chinese, safe_embedding, tokenization_version
from backend.temporal import active_at, local_instant, reference_time
from .models import MemoryValidationError


def parse_vector(record: dict) -> list[float]:

    try:
        vector = json.loads(record["vector_json"])

        if (
            not isinstance(vector, list)
            or not vector
            or len(vector) != record["dimension"]
            or any(
                type(x) not in (int, float)
                or not math.isfinite(x)
                for x in vector
            )
            or not any(vector)
        ):
            raise ValueError()

        return vector

    except (TypeError, ValueError, KeyError) as exc:
        raise MemoryValidationError(
            "記憶向量無效，請先重建 embedding。"
        ) from exc


def rank_vectors(
    query_record: dict,
    rows: list[dict],
    *,
    top_k: int | None = None,
    min_similarity: float | None = None,
    strict: bool = False,
) -> list[dict]:

    if top_k is not None and top_k < 0:
        raise ValueError("top_k 不得小於零。")

    try:
        query_vector = parse_vector(query_record)
        query_model = query_record["embedding_model"]

        if not query_model or query_model == "none":
            raise MemoryValidationError(
                "Embedding 不可用。"
            )

    except (MemoryValidationError, KeyError):
        if strict:
            raise
        return []

    ranked = []

    for row in rows:
        try:
            if row.get("embedding_model") != query_model:
                raise MemoryValidationError("Embedding model 不一致。")

            vector = parse_vector(row)
            if len(vector) != len(query_vector):
                raise MemoryValidationError("Embedding 維度不一致。")

        except MemoryValidationError:
            if strict:
                raise
            continue

        similarity = cosine_similarity(
            query_vector,
            vector,
        )

        if min_similarity is not None and similarity <= min_similarity:
            continue

        ranked.append({
            **row,
            "cosine": similarity,
        })

    ranked.sort(key=lambda row: (-row["cosine"], row["id"]))

    if top_k is not None:
        ranked = ranked[:top_k]

    return ranked


def cosine_similarity(v1: List[float], v2: List[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    norm = math.sqrt(sum(a * a for a in v1)) * math.sqrt(sum(b * b for b in v2))
    return max(-1.0, min(1.0, dot / norm)) if norm else 0.0


def check_recurrence_match(db_path: str, user_id: str, memory_id: str, query_date: str) -> bool:
    """檢查重複型事件在指定日期是否符合每週或每月規則"""
    recs = db_fetch_recurrences(db_path, user_id, memory_id)
    if not recs:
        return True
    try:
        dt = datetime.strptime(query_date, "%Y-%m-%d")
    except ValueError:
        return True

    weekday_map = {0: "MON", 1: "TUE", 2: "WED", 3: "THU", 4: "FRI", 5: "SAT", 6: "SUN"}
    day_code = weekday_map[dt.weekday()]

    for r in recs:
        if r["start_date"] and query_date < r["start_date"]:
            continue
        if r["end_date"] and query_date >= r["end_date"]:
            continue
        start = datetime.fromisoformat(r["start_date"])
        interval = max(1, r["interval_value"])
        if r["frequency"] == "WEEKLY" and r["weekdays_json"]:
            allowed = json.loads(r["weekdays_json"])
            weeks = ((dt - start).days + start.weekday()) // 7
            if day_code in allowed and weeks % interval == 0:
                return True
        elif r["frequency"] == "MONTHLY" and r["day_of_month"]:
            months = (dt.year - start.year) * 12 + dt.month - start.month
            if dt.day == int(r["day_of_month"]) and months % interval == 0:
                return True
    return False


def hybrid_search(
    db_path: str,
    query_text: str,
    mode: str = "current",
    query_date: str | None = None,
    top_k: int = 5,
    user_id: str = "",
    ranking: str = "rrf",
    allow_mock: bool = True,
) -> List[Dict[str, Any]]:
    """
    執行 BM25 + 向量搜尋 + RRF 融合，並依 mode (current / at_date / original / revision_history) 與 query_date 篩選有效記憶版本
    """
    if not user_id:
        raise ValueError("缺少登入使用者識別。")
    point = reference_time(query_date)
    calendar_day = point.date().isoformat()
    if mode not in ("current", "at_date", "original", "revision_history") or ranking not in ("rrf", "bm25", "vector"):
        raise ValueError("無效的檢索模式。")
    q_tokens = set(tokenize_chinese(query_text))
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
        d["tokens"] = (json.loads(d["tokens_json"]) if d["prep_version"] == tokenization_version()
                       else tokenize_chinese(d["search_text"]))
        d["vec"] = json.loads(d["vector_json"])
        docs.append(d)

    # 先檢查有效版本，避免舊版擠占任一路的前 20 筆。
    versions = {}
    for d in docs:
        if d["status"] != "corrected":
            versions[d["logical_id"]] = min(versions.get(d["logical_id"], d["version"]), d["version"])
    def eligible(d):
        # 修訂歷程允許查看所有版本
        if mode == "revision_history":
            return True

        # 一般查詢仍排除已更正的錯誤資訊
        if d["status"] == "corrected":
            return False
        if mode == "original":
            return (d["version"] == versions[d["logical_id"]]
                    and (not d["valid_from"] or local_instant(d["valid_from"]) <= point))
        in_window = active_at(d, point)
        if mode == "at_date":
            return in_window and check_recurrence_match(db_path, user_id, d["id"], calendar_day)
        return in_window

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
        comparable = bool(q_vec) and d.get("embedding_model") == q_model
        d["cosine"] = cosine_similarity(q_vec, d["vec"]) if comparable else 0.0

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
            del d[key]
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
