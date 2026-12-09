"""R3 P2-17 回归：estimate 与真跑的结构口径对齐。

(1) 单章书：规则分段非空即采用，不得按 3000 字兜底虚报章数；
(2) 超长章按虚拟化判据绑成不可拆组，不得每章自成一组。
"""
from types import SimpleNamespace

from core.estimate import chapter_groups, chapter_token_sizes

_SENT = "他推开门，屋里静得能听见自己的心跳声。"


def _req(path, **kw):
    base = dict(input_path=str(path), input_mode="single_file",
                input_format="txt", context_window=8000,
                author_style="", refactor_gates={})
    base.update(kw)
    return SimpleNamespace(**base)


def test_single_chapter_book_counts_one_chapter(tmp_path):
    book = tmp_path / "book.txt"
    book.write_text("第一章 唯一\n" + _SENT * 500, encoding="utf-8")
    sizes = chapter_token_sizes(_req(book))
    assert len(sizes) == 1


def test_oversized_chapter_forms_virtual_group(tmp_path):
    book = tmp_path / "book.txt"
    para = _SENT * 45  # 约 810 字一段
    body = "\n\n".join([para] * 9)  # 约 7300 字 > trigger 4320
    book.write_text("第一章 超长\n" + body, encoding="utf-8")
    groups = chapter_groups(_req(book))
    assert len(groups) == 1
    label, ids, _tokens = groups[0]
    assert label == ("virtual", "1")
    assert len(ids) >= 3 and ids[0] == "1_0"
