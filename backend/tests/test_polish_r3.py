"""R3 P2-09 回归：polish 调用必须带 max_tokens 且温度读配置。

旧 payload 无 max_tokens：整批去味输出被服务端默认上限截断后
保真校验必不过、整批白花钱；温度写死 0.4 不受用户配置管辖。
"""
import asyncio
from types import SimpleNamespace

from core.polish import polish_chapter_texts


def _run_with_captured_payload(monkeypatch, req):
    captured = {}

    async def fake_call(client, api_url, payload, emit, run_id, **kw):
        captured.update(payload)
        if kw.get("validate"):
            kw["validate"]("润色后的第一章内容。" * 8)
        return ("", {"prompt_tokens": 5, "completion_tokens": 5}, 0)

    monkeypatch.setattr("core.api_client.call_with_retry", fake_call)
    texts = {"1": "原始第一章内容。" * 8}
    ep = {"model": "m", "api_url": "https://x/v1", "api_key": "k"}
    polished, _usage = asyncio.run(
        polish_chapter_texts(object(), req, ep, texts, "run1"))
    assert polished is not None
    return captured


def test_payload_has_max_tokens_and_configured_temperature(monkeypatch):
    req = SimpleNamespace(
        temperatures=SimpleNamespace(polish=0.9, refactor=0.8))
    payload = _run_with_captured_payload(monkeypatch, req)
    assert payload["temperature"] == 0.9
    assert isinstance(payload.get("max_tokens"), int)
    assert payload["max_tokens"] > 0


def test_old_req_without_polish_field_falls_back_to_0_4(monkeypatch):
    req = SimpleNamespace(temperatures=SimpleNamespace(refactor=0.8))
    payload = _run_with_captured_payload(monkeypatch, req)
    assert payload["temperature"] == 0.4
    assert payload["max_tokens"] > 0
