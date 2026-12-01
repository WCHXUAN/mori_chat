"""資訊擷取測試。

離線單元測試（不需 API Key）：
    python -m unittest -v test_extraction

實際呼叫 Groq（需 GROQ_API_KEY）：
    python test_extraction.py --live
"""
import json
import sys
import time
import unittest
from types import SimpleNamespace

try:
    from backend.memory.extraction import (
        ExtractionError, ExtractionResult, extract_facts, validate_source_quotes,
    )
    HAS_DEPS = True
except ImportError:  # 未安裝 pydantic
    HAS_DEPS = False


def _fact(**kw):
    base = {
        "fact_type": "情緒", "subject": "使用者", "event": None,
        "relation": "情緒狀態", "value": "很累", "modality": "已確定",
        "time_expression": "昨天", "temporal_scope": "暫時性",
        "source_quote": "我昨天很累",
    }
    base.update(kw)
    return base


class FakeClient:
    def __init__(self, payload):
        self.payload, self.closed, self.calls = payload, False, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content=self.payload)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    def close(self):
        self.closed = True


@unittest.skipUnless(HAS_DEPS, "需要安裝 pydantic")
class ExtractionTests(unittest.TestCase):
    def test_product_accepts_classification_aliases_without_weakening_strict_parse(self):
        payload = json.dumps({"facts": [_fact(fact_type="時間"), _fact(fact_type=[])]})
        result = extract_facts("我昨天很累", client=FakeClient(payload), validate_quotes=False)
        self.assertEqual([row.fact_type for row in result.facts], ["日期"])
        self.assertEqual(len(result._invalid_source_ids), 1)
        with self.assertRaises(ExtractionError):
            extract_facts("我昨天很累", client=FakeClient(payload))

    def test_empty_text_skips_api(self):
        client = FakeClient("{}")
        self.assertEqual(extract_facts("   ", client=client).facts, [])
        self.assertEqual(client.calls, [])

    def test_valid_result(self):
        client = FakeClient(json.dumps({"facts": [_fact()]}))
        result = extract_facts("我昨天很累", client=client)
        self.assertEqual(result.facts[0].value, "很累")
        self.assertEqual(client.calls[0]["response_format"]["type"], "json_schema")
        self.assertFalse(client.closed)  # 注入的 client 由呼叫端管理

    def test_quote_not_in_text_rejected(self):
        client = FakeClient(json.dumps({"facts": [_fact(source_quote="我今天很開心")]}))
        with self.assertRaises(ExtractionError):
            extract_facts("我昨天很累", client=client)

    def test_blank_quote_rejected(self):
        result = ExtractionResult.model_validate({"facts": [_fact(source_quote=" ")]})
        with self.assertRaises(ExtractionError):
            validate_source_quotes(result, "我昨天很累")

    def test_invalid_json_becomes_extraction_error(self):
        with self.assertRaises(ExtractionError):
            extract_facts("我昨天很累", client=FakeClient("not json"))

    def test_invalid_enum_rejected(self):
        client = FakeClient(json.dumps({"facts": [_fact(modality="大概")]}))
        with self.assertRaises(ExtractionError):
            extract_facts("我昨天很累", client=client)

    def test_batch_can_keep_other_valid_schema_rows(self):
        payload = json.dumps({"facts": [_fact(source_message_id="U1"),
                                        _fact(source_message_id="U2", modality="大概")]})
        result = extract_facts("批次資料", client=FakeClient(payload), validate_quotes=False)
        self.assertEqual([fact.source_message_id for fact in result.facts], ["U1"])
        self.assertEqual(result._invalid_source_ids, ["U2"])

    def test_missing_api_key(self):
        import os
        old = os.environ.pop("GROQ_API_KEY", None)
        try:
            with self.assertRaises(ExtractionError) as ctx:
                extract_facts("我昨天很累")
            self.assertEqual(ctx.exception.status, 503)
        finally:
            if old is not None:
                os.environ["GROQ_API_KEY"] = old


def run_live():
    text = input("請輸入聊天內容：")
    start = time.perf_counter()
    result = extract_facts(text)
    print("\n===== AI 資訊擷取結果 =====\n")
    print(result.model_dump_json(indent=2))
    print(f"\n擷取耗時：{time.perf_counter() - start:.2f} 秒")


if __name__ == "__main__":
    if "--live" in sys.argv:
        run_live()
    else:
        unittest.main(argv=[sys.argv[0], "-v"])
