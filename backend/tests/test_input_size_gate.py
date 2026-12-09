"""审计 H1：入口输入体积闸门。

validate_request_paths 必须在读入全文之前按字节数拦截超大输入，
报错要给出实际大小与上限，且正常小文件不受影响。
"""
from types import SimpleNamespace

import pytest

import utils.paths as paths_mod
from utils.paths import PathValidationError, validate_request_paths


def _req(tmp_path, input_path, mode="single_file", fmt="txt"):
    out = tmp_path / "out"
    return SimpleNamespace(
        input_path=str(input_path), output_path=str(out),
        input_mode=mode, input_format=fmt,
        api_url="https://example.com/v1", model="m",
        diagnose_json=None,
    )


def test_oversized_single_file_rejected(tmp_path, monkeypatch):
    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * 2048)
    monkeypatch.setattr(paths_mod, "MAX_INPUT_FILE_BYTES", 1024)
    with pytest.raises(PathValidationError) as ei:
        validate_request_paths(_req(tmp_path, big))
    assert "过大" in str(ei.value)


def test_total_size_rejected_in_multi_file(tmp_path, monkeypatch):
    d = tmp_path / "in"
    d.mkdir()
    for i in range(3):
        (d / f"ch{i}.txt").write_bytes(b"x" * 800)
    monkeypatch.setattr(paths_mod, "MAX_INPUT_FILE_BYTES", 10 * 1024)
    monkeypatch.setattr(paths_mod, "MAX_INPUT_TOTAL_BYTES", 1024)
    with pytest.raises(PathValidationError) as ei:
        validate_request_paths(_req(tmp_path, d, mode="multi_file"))
    assert "总大小" in str(ei.value)


def test_normal_file_passes(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    f = src / "ok.txt"
    f.write_text("第一章 开始\n正文", encoding="utf-8")
    inp, out = validate_request_paths(_req(tmp_path, f))
    assert inp == f
    assert out.exists()
