"""R3 splitter 修复回归（P2-01 起，后续条目续加）。"""
import asyncio
from types import SimpleNamespace

from core.splitter import (_read_docx, _read_txt_auto_encoding,
                           _segments_from_rule_matches, _split_by_paragraph,
                           _split_single_file, detect_chapters)


def test_p2_01_fallback_segment_ids_are_sequential():
    """兜底切段的 id/文件名必须是枚举序号 1,2,3…，
    旧实现用字符偏移产出 1/3001/6001 的跳号。"""
    req = SimpleNamespace(chapter_markers=[], ai_split=False)
    text = "无标题的正文内容" * 1600  # 12800 字 → 5 段
    chapters, detection, _usage = asyncio.run(
        _split_single_file(req, text, None))
    assert detection["mode"] == "fallback"
    assert [c["id"] for c in chapters] == ["1", "2", "3", "4", "5"]
    assert [c["filename"] for c in chapters] == [
        "段001.txt", "段002.txt", "段003.txt", "段004.txt", "段005.txt"]
    assert "".join(c["text"] for c in chapters) == text


def test_p2_03_gb18030_only_chars_not_silently_misdecoded(tmp_path):
    """GB18030 四字节生僻字经 GBK 会「成功」解成另一个汉字；
    改用 gb18030 后必须原样读回，普通 GBK 文件也不受影响。"""
    text = "𐮷野家与䶮的传说"
    p = tmp_path / "gb18030.txt"
    p.write_bytes(text.encode("gb18030"))
    assert _read_txt_auto_encoding(p) == text
    p2 = tmp_path / "gbk.txt"
    p2.write_bytes("简体中文标题".encode("gbk"))
    assert _read_txt_auto_encoding(p2) == "简体中文标题"


def test_p2_04_docx_tables_are_read_in_body_order(tmp_path):
    """docx 表格内容不得被静默丢弃，且保持与段落的交错顺序。"""
    from docx import Document

    doc = Document()
    doc.add_paragraph("段落甲")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "表格甲"
    table.rows[0].cells[1].text = "表格乙"
    doc.add_paragraph("段落乙")
    p = tmp_path / "with_table.docx"
    doc.save(str(p))
    text = _read_docx(p)
    assert "表格甲" in text and "表格乙" in text
    assert text.index("段落甲") < text.index("表格甲") < text.index("段落乙")


def test_p2_05_inline_heading_does_not_swallow_body_into_title():
    """标题与正文同行时，标题只取命中片段加小标题，
    不得把整行正文当作章节名（旧实现标题长达整行）。"""
    text = ("他翻开书。第一章 初入江湖 他走进了客栈，要了一壶酒，"
            "坐下来慢慢喝。故事就这样开始了，江湖恩怨自此展开。")
    matches, _mode = detect_chapters(text)
    segs = _segments_from_rule_matches(text, matches)
    titles = [t for t, _body in segs]
    assert "第一章 初入江湖" in titles
    assert all("走进了客栈" not in t for t in titles)


def test_p2_06_loose_dedupe_exempts_volume_chapter_reset():
    """无换行分卷书：第二卷的「第一章」不得被 loose 去重折叠，
    旧实现 4 个标题只剩 3 个、两卷并成一章。"""
    text = ("第一卷 风起。正文内容若干。第一章 初入。正文内容若干。"
            "第二卷 云涌。正文内容若干。第一章 重逢。正文内容若干。")
    matches, mode = detect_chapters(text)
    assert mode.endswith("loose")
    assert len(matches) == 4


def test_p2_02_oversized_single_paragraph_is_split():
    """无空行、无换行、无标点的 5000 字单段，上限 1000 时必须切开，
    旧实现原样放行一段 5000 字，虚拟化失效。"""
    parts = _split_by_paragraph("长" * 5000, 1000)
    assert len(parts) >= 5
    assert all(len(p) <= 1000 for p in parts)
    assert "".join(parts) == "长" * 5000


def test_p2_02_single_newline_paragraph_split_at_sentences():
    """只有单换行的长段应按句末标点切分，不得整段放行。"""
    para = "\n".join("这是一个完整的句子需要被正确切分处理。" for _ in range(60))
    parts = _split_by_paragraph(para, 500)
    assert len(parts) >= 3
    assert all(len(p) <= 500 for p in parts)
