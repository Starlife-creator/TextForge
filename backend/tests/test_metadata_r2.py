"""R2-13：EPUB/DOCX 元数据与成品内嵌 AI 声明。"""
import io
import zipfile
from pathlib import Path

from core.document import write_chapters_docx
from core.epub import build_epub
from core.finalize import _write_with_backup


def test_epub_opf_has_modified_and_creator():
    data = build_epub([{"id": "1", "title": "第一章", "text": "正文"}],
                      title="测试书", author="某作者")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
    assert "dcterms:modified" in opf
    assert "<dc:creator>某作者</dc:creator>" in opf


def test_epub_opf_omits_empty_creator():
    data = build_epub([{"id": "1", "title": "第一章", "text": "正文"}], title="测试书")
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
    assert "<dc:creator>" not in opf
    assert "dcterms:modified" in opf


def test_docx_core_properties(tmp_path):
    out = tmp_path / "x.docx"
    write_chapters_docx(["第一章正文"], str(out), rich=True,
                        title="测试书", author="某作者")
    from docx import Document
    cp = Document(str(out)).core_properties
    assert cp.title == "测试书"
    assert cp.author == "某作者"
    assert cp.created is not None and cp.modified is not None


def test_statement_placement_txt_end_docx_first(tmp_path):
    txt = tmp_path / "m.txt"
    _write_with_backup(txt, ["正文A"], "txt", tmp_path / "bk",
                       statement="声明内容")
    assert txt.read_text(encoding="utf-8").endswith("声明内容")
    docx = tmp_path / "m.docx"
    _write_with_backup(docx, ["正文A"], "docx", tmp_path / "bk",
                       statement="声明内容")
    from docx import Document
    paras = [p.text for p in Document(str(docx)).paragraphs if p.text.strip()]
    assert paras[0] == "声明内容"
