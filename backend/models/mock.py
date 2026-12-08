from __future__ import annotations
from .base import BaseModelAdapter


class MockAdapter(BaseModelAdapter):
    def __init__(self):
        super().__init__("mock")

    def chat(self, messages, tools=None, max_output_tokens=None, **kwargs):
        raise NotImplementedError("MockAdapter 不呼叫遠端模型；由 ModelRouter 處理固定回覆。")
