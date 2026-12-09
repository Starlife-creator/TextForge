"""R3 P2-18 回归：成品文件名必须有长度上限且截断不撞名。"""
from core.finalize import _safe_filename


def test_long_name_truncated_to_80_with_hash():
    name = "超长书名" * 40  # 160 字
    out = _safe_filename(name)
    assert len(out) == 80
    assert out.startswith(name[:71])


def test_distinct_long_names_do_not_collide_after_truncation():
    a = _safe_filename("共同前缀" * 20 + "甲" * 40)
    b = _safe_filename("共同前缀" * 20 + "乙" * 40)
    assert a != b


def test_short_and_reserved_names_unchanged():
    assert _safe_filename("我的书") == "我的书"
    assert _safe_filename("CON") == "_CON"
    assert _safe_filename("a/b:c") == "a_b_c"
    assert _safe_filename("") == "重构终稿"
