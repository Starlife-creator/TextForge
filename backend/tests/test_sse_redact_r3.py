"""R3 P3-08 回归：SSE 出口消息必须先脱敏后截断。

异常原文可能携带 api_key 等凭据；HTTP/日志侧已脱敏，
SSE 通道此前直发。此处守卫 pipeline_runner 的统一出口。
"""
from routes.pipeline_runner import _sse_message


def test_secret_in_exception_text_is_masked():
    secret = "sk-" + "1234567890" + "abcdef"  # 拼接避免字面量被外部过滤改写
    msg = _sse_message(Exception(f"调用失败 api_key={secret} 请重试"))
    assert secret not in msg
    assert "***" in msg


def test_bearer_token_masked_and_truncation_after_masking():
    long_secret = "sk-" + "a" * 600
    msg = _sse_message(f"Authorization: Bearer {long_secret}")
    assert len(msg) <= 500
    assert "aaaa" not in msg


def test_plain_message_passthrough():
    assert _sse_message("模型返回空内容") == "模型返回空内容"
    assert _sse_message("x" * 600, 300) == "x" * 300
