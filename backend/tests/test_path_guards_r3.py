"""R3 P3-16 回归：两处路径口径修正。

(1) _read_comparison 须对未解析路径判符号链接，链接条目拒绝；
(2) _read_chapter_text_candidates 单个候选非法时跳过而非整单 400。
"""
import pytest

from routes.chapters import _read_chapter_text_candidates
from routes.status import _read_comparison


def test_comparison_symlink_rejected_normal_file_ok(tmp_path):
    comp = tmp_path / "comparisons"
    comp.mkdir()
    real = comp / "real_target.md"
    real.write_text("真实正文", encoding="utf-8")
    link = comp / "chapter_2.comparison.md"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("当前环境不允许创建符号链接")
    assert _read_comparison(comp, "chapter_2.comparison.md") == []
    normal = comp / "chapter_1.comparison.md"
    normal.write_text("正常对照正文", encoding="utf-8")
    out = _read_comparison(comp, "chapter_1.comparison.md")
    assert out and out[0]["text"] == "正常对照正文"


def test_bad_candidate_skipped_not_fatal(tmp_path):
    base = tmp_path / "out"
    base.mkdir()
    good = base / "good.txt"
    good.write_text("可用正文", encoding="utf-8")
    link = base / "link.txt"
    try:
        link.symlink_to(good)
    except OSError:
        link = None
    candidates = ["../escape.txt", "good.txt"]
    if link is not None:
        candidates = ["link.txt", "../escape.txt", "good.txt"]
    assert _read_chapter_text_candidates(base, candidates) == "可用正文"
