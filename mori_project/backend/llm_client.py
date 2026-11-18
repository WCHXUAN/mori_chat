# -*- coding: utf-8 -*-
"""
外部模型介接模組 (對應提案「表 3 模組的輸入、處理與輸出」)
支援兩種模式無縫切換：
1. 預設免金鑰 Mock 模式 (MOCK_MODE=true)：使用決定性規則與語意向量模擬，100% 可重現、免 API 費用即可驗證所有資料表與重播流程。
2. 真實雲端 API 模式 (設定環境變數 OPENAI_API_KEY 或 GEMINI_API_KEY 且 MOCK_MODE=false)：自動呼叫真實 LLM 與 Embedding 模型。
"""

import os
import re
import math
import json
import urllib.request
from typing import List, Dict, Any


CUSTOM_DICT = [
    "使用者", "小安", "小芸", "阿哲", "看展", "當代藝術展", "活動日期", "同行者",
    "集合地點", "展館入口", "展覽票價", "待確認", "4 月 10 日", "4 月 12 日",
    "美式咖啡", "無糖烏龍茶", "日常飲品偏好", "每週三", "每週五", "人工智慧",
    "理工大樓", "B204", "海邊", "散步", "部門聚餐", "報告繳交"
]


def tokenize_chinese(text: str) -> List[str]:
    """使用自訂繁體中文詞典與二元字詞切分 (若本機有安裝 jieba 則優先調用 jieba)"""
    clean = (text or "").lower().strip()
    try:
        import jieba
        for w in CUSTOM_DICT:
            jieba.add_word(w)
        tokens = [t.strip() for t in jieba.lcut(clean) if t.strip() and not re.match(r"^[，。！？；：、「」（）\s]+$", t)]
        return tokens
    except ImportError:
        tokens = []
        for w in CUSTOM_DICT:
            if w.lower() in clean:
                tokens.append(w.lower())
        stripped = re.sub(r"[^\u4e00-\u9fa5a-z0-9]", "", clean)
        for i in range(len(stripped) - 1):
            bg = stripped[i:i+2]
            if bg not in tokens:
                tokens.append(bg)
        return tokens[:24]


def get_embedding(text: str) -> List[float]:
    """取得文字向量表示（支援 OpenAI Embedding API 或內建 8 維語意特徵向量）"""
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    mock_mode = os.environ.get("MOCK_MODE", "true").lower() != "false"

    if api_key and not mock_mode:
        req = urllib.request.Request(
            "https://api.openai.com/v1/embeddings",
            data=json.dumps({
                "model": os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small"),
                "input": text
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}"
            }
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            vec = payload["data"][0]["embedding"]
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            return [round(x / norm, 6) for x in vec]

    # 內建可解釋繁體中文語意向量 (8 維度)
    v = [0.05] * 8
    if re.search(r"日期|哪天|幾號|月|日|時候|原先|原本|改期|星期|每週", text):
        v[0] += 0.85
    if re.search(r"展|藝術|參觀|出遊|活動|門票|票價|海邊|散步", text):
        v[1] += 0.82
    if re.search(r"小安|小芸|阿哲|同行|誰|陪|朋友|同組|隊友", text):
        v[2] += 0.80
    if re.search(r"地點|哪裡|入口|展館|教室|理工|B204|集合", text):
        v[3] += 0.80
    if re.search(r"咖啡|茶|烏龍|美式|飲料|喝|偏好|點餐|聚餐", text):
        v[4] += 0.88
    if re.search(r"人工智慧|課|每週|週三|週五|學期|專題|報告", text):
        v[5] += 0.86
    if re.search(r"票價|多少錢|待確認|還要查|尚未", text):
        v[6] += 0.78
    if re.search(r"準備|相機|電池|路線", text):
        v[7] += 0.75

    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [round(x / norm, 4) for x in v]
