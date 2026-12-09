"""R3 P3-17 回归：StartRequest 单条长度封顶。

M6 封顶了条数，单条长度未封：超长条目被多处整份复制进
prompt/progress。此处守卫列表单条、name_map 键值、标量字段。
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


def test_oversized_list_item_rejected():
    with pytest.raises(ValidationError):
        StartRequest(**_base(forbidden_canon=["x" * 2001]))
    with pytest.raises(ValidationError):
        StartRequest(**_base(chapter_markers=["标" * 2001]))
    req = StartRequest(**_base(forbidden_canon=["x" * 2000]))
    assert len(req.forbidden_canon[0]) == 2000


def test_name_map_and_scalar_lengths():
    with pytest.raises(ValidationError):
        StartRequest(**_base(name_map={"旧": "新" * 501}))
    with pytest.raises(ValidationError):
        StartRequest(**_base(api_key="k" * 4097))
    req = StartRequest(**_base(name_map={"旧名": "新名"}, api_key="k" * 100))
    assert req.name_map == {"旧名": "新名"}
