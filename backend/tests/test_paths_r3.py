"""R3 P3-09 回归：路径校验先判后建，被拒请求不得留痕。

旧实现先 mkdir 再比较：output 指向输入目录内部时请求虽被拒，
目录却已被建出，恰是该校验要防的污染。
"""
from types import SimpleNamespace

import pytest

from utils.paths import PathValidationError, validate_request_paths


def _req(input_path, output_path):
    return SimpleNamespace(
        input_path=str(input_path), output_path=str(output_path),
        input_mode="multi_file", input_format="txt",
        api_url="http://localhost:1234/v1", model="m",
        diagnose_json=None,
    )


def test_rejected_output_inside_input_creates_nothing(tmp_path):
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    (in_dir / "a.txt").write_text("正文", encoding="utf-8")
    bad_out = in_dir / "out"
    with pytest.raises(PathValidationError):
        validate_request_paths(_req(in_dir, bad_out))
    assert not bad_out.exists()


def test_valid_paths_create_output_dir(tmp_path):
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    (in_dir / "a.txt").write_text("正文", encoding="utf-8")
    out_dir = tmp_path / "out"
    validate_request_paths(_req(in_dir, out_dir))
    assert out_dir.is_dir()
    assert not (out_dir / ".textforge_write_probe").exists()
