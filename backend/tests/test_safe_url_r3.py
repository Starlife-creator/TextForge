"""R3 P3-11 回归：_safe_url 必须遮蔽 query 中的凭据参数。

此前只剥 userinfo：?api_key=… 形态的密钥经探测错误回显
进入 HTTP 响应与 backend.log。密钥用拼接构造避免字面量干扰。
"""
from routes.system import _safe_url
from utils.redact import _mask_url_query

_SECRET = "live-" + "9f8e7d6c5b4a3210"


def test_query_api_key_masked():
    url = f"https://api.example.com/v1/models?api_key={_SECRET}&x=1"
    out = _safe_url(url)
    assert _SECRET not in out
    assert "api_key=***" in out
    assert "x=1" in out  # 非敏感参数保留


def test_userinfo_still_stripped_and_token_param_masked():
    url = f"https://user:pw123456@api.example.com/v1?token={_SECRET}"
    out = _safe_url(url)
    assert "pw123456" not in out
    assert _SECRET not in out


def test_plain_url_and_free_text_untouched():
    assert _safe_url("https://api.example.com/v1/models") == \
        "https://api.example.com/v1/models"
    assert _mask_url_query("普通文本没有网址") == "普通文本没有网址"
    assert _mask_url_query("https://h/v1?model=gpt&top=3") == \
        "https://h/v1?model=gpt&top=3"
