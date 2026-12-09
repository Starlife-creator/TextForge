"""R3 P2-14 回归：占位词 todo 必须词边界匹配。

子串匹配会把 Mastodon、西班牙语 todo 等正常正文判为占位符
BAD 硬伤，触发无谓重写。forbidden 等子串口径不在此列。
"""
from core.quality import PLACEHOLDERS, find_hits


def test_todo_inside_other_words_not_hit():
    assert find_hits("他在 Mastodon 上发了一条动态，很多人点赞。",
                     PLACEHOLDERS, word_boundary_latin=True) == []
    assert find_hits("el método científico fue descrito con detalle.",
                     PLACEHOLDERS, word_boundary_latin=True) == []


def test_real_todo_placeholder_still_hit():
    hits = find_hits("这一段 TODO 待完，正文还没写。",
                     PLACEHOLDERS, word_boundary_latin=True)
    assert [h[0] for h in hits] == ["todo"]
    hits = find_hits("他写下 todo: 补全这一章的结尾部分。",
                     PLACEHOLDERS, word_boundary_latin=True)
    assert [h[0] for h in hits] == ["todo"]


def test_default_substring_semantics_unchanged():
    # forbidden_canon / 旧名映射走默认子串口径，行为不变
    hits = find_hits("他在 Mastodon 上发动态", ["todo"])
    assert [h[0] for h in hits] == ["todo"]
    # 中文占位词不受拉丁边界影响
    hits = find_hits("此处省略三百字，后文再表。",
                     PLACEHOLDERS, word_boundary_latin=True)
    assert [h[0] for h in hits] == ["此处省略"]
