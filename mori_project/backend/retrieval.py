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
from typing import List, Dict, Any, Optional
from .database import get_connection
from .llm_client import tokenize_chinese, get_embedding


def cosine_similarity(v1: List[float], v2: List[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    return round(max(0.0, min(1.0, dot)), 4)


def check_recurrence_match(conn, memory_id: str, query_date: str) -> bool:
    """檢查重複型事件在指定日期是否符合每週或每月規則"""
    recs = conn.execute(
        "SELECT * FROM memory_recurrences WHERE memory_id = ?", (memory_id,)
    ).fetchall()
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
        if r["frequency"] == "WEEKLY" and r["weekdays_json"]:
            allowed = json.loads(r["weekdays_json"])
            if day_code in allowed:
                return True
        elif r["frequency"] == "MONTHLY" and r["day_of_month"]:
            if dt.day == int(r["day_of_month"]):
                return True
    return False


def hybrid_search(
    db_path: str,
    query_text: str,
    mode: str = "current",
    query_date: str = "2026-04-05",
    top_k: int = 5
) -> List[Dict[str, Any]]:
    """
    執行 BM25 + 向量搜尋 + RRF 融合，並依 mode (current / at_date / original) 與 query_date 篩選有效記憶版本
    """
    q_tokens = tokenize_chinese(query_text)
    q_vec = get_embedding(query_text)

    with get_connection(db_path) as conn:
        rows = conn.execute("""
            SELECT m.*, ms.search_text, ms.text_hash, ms.tokens_json, ms.vector_json
            FROM memories m
            JOIN memory_search ms ON m.id = ms.memory_id
        """).fetchall()

        if not rows:
            return []

        docs = []
        for r in rows:
            d = dict(r)
            d["tokens"] = json.loads(d["tokens_json"])
            d["vec"] = json.loads(d["vector_json"])
            docs.append(d)

        N = len(docs)
        avgdl = sum(len(d["tokens"]) for d in docs) / max(1, N)
        k1, b = 1.5, 0.75

        for d in docs:
            bm25_score = 0.0
            for qt in q_tokens:
                df = sum(1 for doc in docs if qt in doc["tokens"])
                idf = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
                tf = d["tokens"].count(qt)
                if tf > 0:
                    denom = tf + k1 * (1.0 - b + b * (len(d["tokens"]) / max(1.0, avgdl)))
                    bm25_score += idf * ((tf * (k1 + 1.0)) / denom)
            d["bm25"] = round(max(0.0, bm25_score), 4)
            d["cosine"] = cosine_similarity(q_vec, d["vec"])

        # 兩路各取前 20 筆計算名次
        bm25_sorted = sorted(docs, key=lambda x: (-x["bm25"], x["id"]))
        for idx, d in enumerate(bm25_sorted):
            d["bm25_rank"] = idx + 1

        vec_sorted = sorted(docs, key=lambda x: (-x["cosine"], x["id"]))
        for idx, d in enumerate(vec_sorted):
            d["vec_rank"] = idx + 1

        # RRF 排名倒數加總：score(m) = Σ 1/(60 + rank(m))
        for d in docs:
            rrf = 0.0
            if d["bm25_rank"] <= 20:
                rrf += 1.0 / (60.0 + d["bm25_rank"])
            if d["vec_rank"] <= 20:
                rrf += 1.0 / (60.0 + d["vec_rank"])
            d["rrf_score"] = round(rrf, 5)

            # 核對狀態與有效期間
            status = d["status"]
            if status == "corrected":
                d["eligible"] = False
                d["filter_reason"] = "已排除 (status=corrected 理解錯誤舊版)"
            elif mode == "original":
                has_hist = any(
                    x["logical_id"] == d["logical_id"] and x["status"] == "historical"
                    for x in docs
                )
                d["eligible"] = (status == "historical") if has_hist else (status == "current")
                d["filter_reason"] = "original 模式取變更前歷史版本" if d["eligible"] else "略過非原訂版本"
            elif mode == "at_date":
                vf = d["valid_from"]
                vt = d["valid_to"]
                in_window = (not vf or query_date >= vf) and (not vt or query_date < vt)
                rec_ok = check_recurrence_match(conn, d["id"], query_date)
                d["eligible"] = in_window and rec_ok
                d["filter_reason"] = "符合指定日期區間與週期" if d["eligible"] else "不在指定日期有效區間內"
            else:
                d["eligible"] = (status == "current")
                d["filter_reason"] = "目前有效版本 (current)" if d["eligible"] else "略過舊版"

            # 移除內部暫存陣列以利 JSON 序列化
            del d["tokens"]
            del d["vec"]

        final_sorted = sorted(
            docs,
            key=lambda x: (0 if x["eligible"] else 1, -x["rrf_score"], x["id"])
        )
        return final_sorted[:top_k]
