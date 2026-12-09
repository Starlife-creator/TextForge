"""审计 M6：StartRequest 入口校验补齐。

温度越界、超长 author_style、非法 models 结构都应在入口 422
（ pydantic ValidationError ），而不是靠下游 API 报错暴露。
"""
import pytest
from pydantic import ValidationError

from models.start_request import StartRequest, Temperatures

BASE = dict(input_mode="single_file", input_path="a.txt",
            output_path="out", input_format="txt",
            api_url="https://example.com/v1/chat/completions", model="m",
            context_window=32768)


def test_temperature_out_of_range_rejected():
    with pytest.raises(ValidationError):
        Temperatures(refactor=99.0)
    with pytest.raises(ValidationError):
        StartRequest(**BASE, temperatures={"diagnose": -1})


def test_author_style_too_long_rejected():
    with pytest.raises(ValidationError):
        StartRequest(**BASE, author_style="x" * 2001)


def test_models_bad_inner_key_rejected():
    with pytest.raises(ValidationError):
        StartRequest(**BASE, models={"refactor": {"model": "m", "evil": "x"}})


def test_models_too_many_entries_rejected():
    with pytest.raises(ValidationError):
        StartRequest(**BASE, models={f"p{i}": "m" for i in range(17)})


def test_valid_request_still_parses():
    req = StartRequest(**BASE, temperatures={"refactor": 1.5},
                       models={"refactor": {"model": "m2", "api_url": "https://x/v1"}})
    assert req.temperatures.refactor == 1.5
    assert req.models["refactor"]["model"] == "m2"
