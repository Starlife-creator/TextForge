"""R3 P3-12 回归：原子写在 replace 后须对父目录 best-effort fsync。

文件 fsync 只保证内容落盘；POSIX 上目录项不落盘时掉电可丢
新文件。此处以 fsync 调用计数断言目录 fsync 已接上（POSIX）。
"""
import json
import os

import pytest

from utils.atomic import _fsync_dir, atomic_write_json, atomic_write_text

pytestmark = pytest.mark.skipif(os.name == "nt", reason="目录 fsync 仅 POSIX")


def _count_fsyncs(monkeypatch):
    calls = {"n": 0}
    real = os.fsync

    def spy(fd):
        calls["n"] += 1
        return real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    return calls


def test_atomic_write_text_fsyncs_file_and_dir(tmp_path, monkeypatch):
    calls = _count_fsyncs(monkeypatch)
    p = tmp_path / "a.txt"
    atomic_write_text(p, "内容")
    assert p.read_text(encoding="utf-8") == "内容"
    assert calls["n"] >= 2  # 文件 1 次 + 目录 1 次


def test_atomic_write_json_sync_true_fsyncs_dir(tmp_path, monkeypatch):
    calls = _count_fsyncs(monkeypatch)
    p = tmp_path / "a.json"
    atomic_write_json(p, {"k": 1})
    assert json.loads(p.read_text(encoding="utf-8")) == {"k": 1}
    assert calls["n"] >= 2


def test_atomic_write_json_sync_false_skips_fsync(tmp_path, monkeypatch):
    calls = _count_fsyncs(monkeypatch)
    p = tmp_path / "a.json"
    atomic_write_json(p, {"k": 1}, sync=False)
    assert calls["n"] == 0


def test_fsync_dir_never_raises(tmp_path):
    _fsync_dir(tmp_path)
    _fsync_dir(tmp_path / "不存在的子目录")
