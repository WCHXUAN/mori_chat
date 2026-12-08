from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Any


class ModelAdapterError(RuntimeError):
    """模型供應商錯誤的統一包裝。"""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class BaseModelAdapter(ABC):
    """所有模型供應商共用的 Chat Completions 介面。"""

    def __init__(self, model: str):
        self.model = model

    @abstractmethod
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             max_output_tokens: int | None = None, **kwargs):
        """回傳 OpenAI SDK ChatCompletion 物件。"""
        raise NotImplementedError
