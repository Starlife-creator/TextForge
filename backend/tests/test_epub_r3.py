"""R3 epub 修复回归（P2-10 起，后续条目续加）。"""
import io
import zipfile
import xml.etree.ElementTree as ET

from core.epub import build_epub, md_to_html, write_epub


def test_p2_10_control_chars_in_chapter_title_keep_xhtml_parseable():
    """章节标题含 \\x0c 等 XML 非法字符时，nav 与章节页必须仍可解析；
    旧实现只 escape 不清理，ElementTree 报 not well-formed。"""
    chapters = [{"id": "1", "title": "初入\x0c江湖\x0b篇",
                 "text": "正文内容。" * 20}]
    data = build_epub(chapters, title="书名", author="作者")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in ("OEBPS/nav.xhtml", "OEBPS/chapter_1.xhtml",
                     "OEBPS/content.opf"):
            ET.fromstring(zf.read(name))  # 不抛即通过
        nav = zf.read("OEBPS/nav.xhtml").decode("utf-8")
    assert "初入江湖篇" in nav
    assert "\x0c" not in nav and "\x0b" not in nav


def test_p2_12_write_epub_is_atomic_and_complete(tmp_path):
    """write_epub 产物必须是完整可开的 zip，且目录里不留临时文件。"""
    target = tmp_path / "book.epub"
    write_epub(target, [{"id": "1", "title": "第一章",
                         "text": "正文内容。" * 20}], title="书名")
    with zipfile.ZipFile(target) as zf:
        assert zf.testzip() is None
        assert "OEBPS/chapter_1.xhtml" in zf.namelist()
    assert [p.name for p in tmp_path.iterdir()] == ["book.epub"]


def test_p2_11_plain_text_not_mangled_into_italics():
    """标识符/算式里的下划线与星号不得被渲染成斜体；
    真正的 Markdown 斜体仍须正常工作。"""
    assert "<em>" not in md_to_html("变量 my_var_name 与 file_path 值不变")
    assert "<em>" not in md_to_html("计算 3 * 4 * 5 的结果")
    assert "<em>强调</em>" in md_to_html("这是 *强调* 与 _重点_ 内容")
