"""P2-1：去 AI 味保真校验 + 模拟调用全链路。"""
import asyncio

from core.polish import validate_polish, polish_chapter_texts


def test_validate_ok():
    orig = {"1": "林晚走进房间，看着窗外的雨。" * 10}
    pol = {"1": "林晚进屋，望向窗外，雨还在下。" * 10}
    assert validate_polish(orig, pol, names=("林晚",)) == []


def test_validate_rejects_length_collapse():
    orig = {"1": "x" * 1000}
    pol = {"1": "x" * 100}
    assert validate_polish(orig, pol) != []


def test_validate_rejects_lost_name():
    orig = {"1": "林晚" + "走" * 100}
    pol = {"1": "她" + "走" * 100}
    issues = validate_polish(orig, pol, names=("林晚",))
    assert any("林晚" in i for i in issues)


def test_validate_rejects_missing_chapter():
    assert validate_polish({"1": "a", "2": "b"}, {"1": "a"}) != []


def test_polish_flow_with_mocked_llm(monkeypatch):
    async def fake_call(client, api_url, payload, emit, run_id, **kw):
        if kw.get("validate"):
            kw["validate"]("润色后的第一章内容。" * 8 +
                           "\n\n===CHAPTER_BREAK===\n\n" +
                           "润色后的第二章内容。" * 8)
        return ("", {"prompt_tokens": 5, "completion_tokens": 5}, 0)

    monkeypatch.setattr("core.api_client.call_with_retry", fake_call)
    texts = {"1": "原始第一章内容。" * 8, "2": "原始第二章内容。" * 8}
    ep = {"model": "m", "api_url": "https://x/v1/chat/completions", "api_key": "k"}
    polished, usage = asyncio.run(polish_chapter_texts(
        object(), None, ep, texts, "run1", level="light"))
    assert polished is not None and "润色后的第一章" in polished["1"]
    assert usage["prompt_tokens"] == 5
