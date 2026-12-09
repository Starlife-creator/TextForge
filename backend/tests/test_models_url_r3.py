"""R3 P3-10 回归：分阶段 api_url 与 proxy 必须过 scheme 校验。

此前顶层 api_url 有校验、分阶段 models.api_url 与 proxy 独缺，
file:// 地址能通过模型校验并被 pick_endpoint 原样返回。
"""
import pytest
from pydantic import ValidationError

from models.start_request import StartRequest


def _base(**kw):
    base = dict(
        input_mode="single_file", input_path="a.txt",
        output_path="out", input_format="txt",
        api_url="http://localhost:1234/v1", model="m",
        context_window=8000,
    )
    base.update(kw)
    return base


def test_phase_api_url_file_scheme_rejected():
    with pytest.raises(ValidationError):
        StartRequest(**_base(models={
            "phase1": {"model": "m2", "api_url": "file:///etc/passwd",
                       "api_key": "k"}}))


def test_phase_api_url_http_accepted():
    req = StartRequest(**_base(models={
        "phase1": {"model": "m2", "api_url": "https://api.example.com/v1",
                   "api_key": "k"}}))
    assert req.models["phase1"]["api_url"] == "https://api.example.com/v1"


def test_proxy_bad_scheme_rejected_and_good_accepted():
    with pytest.raises(ValidationError):
        StartRequest(**_base(proxy="socks5://127.0.0.1:1080"))
    req = StartRequest(**_base(proxy="http://127.0.0.1:8080"))
    assert req.proxy == "http://127.0.0.1:8080"
    req = StartRequest(**_base(proxy=None))
    assert req.proxy is None
