"""R3 P1-15 回归：服务端只回单边 usage 时，缺失边必须估算回填。

旧实现要求 prompt/completion 同时为 0 才回填；只回 prompt_tokens
的服务端会让 completion 静默记 0 且不带 estimated 标志，账本失真。
"""
import asyncio
import json

from core.api_client import _parse_retry_after, _stream_call


class _Resp:
    status_code = 200
    headers: dict = {}

    def __init__(self, lines):
        self._lines = lines

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _CM:
    def __init__(self, resp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *exc):
        return False


class _Client:
    def __init__(self, lines):
        self._lines = lines

    def stream(self, method, url, json=None):
        return _CM(_Resp(self._lines))


def _sse(obj) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False)


def test_single_sided_usage_fills_missing_side_with_estimate():
    lines = [
        _sse({"choices": [{"delta": {"content": "重写后的正文内容"}}]}),
        # 只回 prompt 一边（部分国产兼容 API 的真实行为）
        _sse({"choices": [], "usage": {"prompt_tokens": 123}}),
        "data: [DONE]",
    ]
    payload = {"model": "m", "stream": True,
               "messages": [{"role": "user", "content": "提示词"}]}
    text, usage = asyncio.run(
        _stream_call(_Client(lines), "http://x", payload, None, None))
    assert text == "重写后的正文内容"
    assert usage["prompt_tokens"] == 123  # 服务端值原样保留
    assert usage["completion_tokens"] > 0  # 缺失边由本地估算回填
    assert usage["estimated"] is True


def test_p2_16_retry_after_http_date_parsed():
    """Retry-After 的 HTTP-date 形式必须换算为剩余秒数，
    旧实现 int() 失败即忽略、退避短于服务端要求连撞限流。"""
    import datetime as dt
    from email.utils import format_datetime

    future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=90)
    seconds = _parse_retry_after(format_datetime(future))
    assert seconds is not None and 80 <= seconds <= 90
    assert _parse_retry_after("45") == 45
    assert _parse_retry_after(None) is None
    assert _parse_retry_after("not-a-date") is None
    past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=10)
    assert _parse_retry_after(format_datetime(past)) == 0


def test_message_style_frame_content_is_read():
    """R3 P2-15：非流式风格的 message 帧正文不得被丢弃，
    旧实现只读 delta.content、这类帧全丢后只剩 EmptyContentError。"""
    lines = [
        _sse({"choices": [{"message": {"content": "网关风格正文"}}]}),
        _sse({"choices": [], "usage": {"prompt_tokens": 10,
                                        "completion_tokens": 20}}),
        "data: [DONE]",
    ]
    payload = {"model": "m", "stream": True,
               "messages": [{"role": "user", "content": "提示词"}]}
    text, _usage = asyncio.run(
        _stream_call(_Client(lines), "http://x", payload, None, None))
    assert text == "网关风格正文"


def test_full_usage_untouched_and_not_estimated():
    lines = [
        _sse({"choices": [{"delta": {"content": "正文"}}]}),
        _sse({"choices": [], "usage": {"prompt_tokens": 10,
                                        "completion_tokens": 20}}),
        "data: [DONE]",
    ]
    payload = {"model": "m", "stream": True,
               "messages": [{"role": "user", "content": "提示词"}]}
    _text, usage = asyncio.run(
        _stream_call(_Client(lines), "http://x", payload, None, None))
    assert usage == {"prompt_tokens": 10, "completion_tokens": 20}
