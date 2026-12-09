"""R3 P5-01：把 regression_test.py 中 chapter_ai/context_probe 的
检查迁入 pytest。

此前两模块在 pytest 中 0% 覆盖（仅脚本套件执行，而脚本只在
Windows CI 跑），恰是 R2-04 出过生产 NameError 的路径。
本文件迁移脚本中的纯函数断言（候选行/置信度/锚点/标记/
URL 归一/深度取值），并为 llm_detect_starts 补 mock 用例
（不需要真 LLM）。
"""
import asyncio
from contextlib import asynccontextmanager

from core.chapter_ai import (
    assess_confidence,
    extract_candidate_lines,
    llm_detect_starts,
    split_by_line_anchors,
    split_by_markers,
)
from core.context_probe import _dig, base_url, observe_overflow, observed_limit
from core.splitter import detect_chapters

AI_BOOK = ("楔子\n楔子正文，交代背景。\n\n"
           "风起于青萍之末\n这一章没有编号。\n正文继续。\n\n"
           "第二章 兵临城下\n正文内容。\n\n"
           "尾声\n一切归于平静。\n")


# ---------- chapter_ai：候选行 ----------

def test_candidate_lines():
    cands = extract_candidate_lines(AI_BOOK)
    texts = [s for _, s in cands]
    assert "风起于青萍之末" in texts
    assert "楔子" in texts and "尾声" in texts
    assert all(len(s) <= 48 for s in texts)


# ---------- chapter_ai：置信度 ----------

def test_confidence_no_heading_is_low():
    ms, _ = detect_chapters("只有正文，没有标题。")
    assert assess_confidence("只有正文，没有标题。", ms, "none")["level"] == "low"


def test_confidence_uneven_lengths_is_low():
    long_book = "第一章 初\n" + "字" * 30000 + "\n第二章 再\n短\n"
    ms, mode = detect_chapters(long_book)
    assert assess_confidence(long_book, ms, mode)["level"] == "low"


def test_confidence_normal_book_is_high():
    normal = "\n".join("第%s章 %s" % (n, "字" * 3000) for n in "一二三四")
    ms, mode = detect_chapters(normal)
    assert assess_confidence(normal, ms, mode)["level"] == "high"


def test_confidence_non_monotonic_numbering_is_low():
    back = ("第一章 初\n" + "字" * 300 + "\n第五章 跳\n" + "字" * 300
            + "\n第三章 回\n" + "字" * 300 + "\n")
    ms, mode = detect_chapters(back)
    assert assess_confidence(back, ms, mode)["level"] == "low"


# ---------- chapter_ai：锚点/标记切割 ----------

def test_split_by_line_anchors_keeps_prologue_and_all_text():
    segs = split_by_line_anchors(AI_BOOK, [1, 4, 8, 11])
    assert len(segs) == 4
    joined = "".join(b for _, b in segs)
    for key in ("楔子正文", "风起于青萍之末", "兵临城下", "一切归于平静"):
        assert key in joined


def test_split_by_line_anchors_ignores_invalid():
    assert split_by_line_anchors(AI_BOOK, [0, 99999]) == []


def test_split_by_markers_exact_match():
    segs = split_by_markers(AI_BOOK, ["楔子", "第二章 兵临城下", "尾声"])
    assert len(segs) == 3
    assert all("楔子正文" not in t for t, _ in segs)
    assert split_by_markers(AI_BOOK, []) == []


# ---------- chapter_ai：LLM 挑选起点（mock） ----------

def test_llm_detect_starts_with_mock_llm(monkeypatch):
    import core.chapter_ai as cai

    monkeypatch.setattr(
        cai, "pick_endpoint",
        lambda req, kind: {"api_url": "http://127.0.0.1:9/v1",
                           "api_key": "k", "model": "m"})

    @asynccontextmanager
    async def fake_client(req, api_url=None, api_key=None):
        yield object()

    async def fake_call(client, url, payload, emit, run_id):
        return ('{"starts": [1, 4]}',
                {"prompt_tokens": 10, "completion_tokens": 5}, 1)

    monkeypatch.setattr(cai, "make_httpx_client", fake_client)
    monkeypatch.setattr(cai, "call_with_retry", fake_call)
    cands = extract_candidate_lines(AI_BOOK)
    starts, usage = asyncio.run(llm_detect_starts(object(), cands))
    valid = {ln for ln, _ in cands}
    assert starts is not None and set(starts) <= valid
    assert usage["prompt_tokens"] == 10 and usage["completion_tokens"] == 5


def test_llm_detect_starts_empty_candidates():
    starts, usage = asyncio.run(llm_detect_starts(object(), []))
    assert starts is None and usage["prompt_tokens"] == 0


# ---------- context_probe ----------

def test_base_url_normalization():
    assert base_url("http://127.0.0.1:1234/v1/chat/completions") == "http://127.0.0.1:1234"
    assert base_url("https://api.x.com/v1/chat/completions") == "https://api.x.com"


def test_dig_variants():
    assert _dig({"default_generation_settings": {"n_ctx": 8192}}) == 8192
    assert _dig({"data": [{"id": "m", "max_context_length": 4096}]}) == 4096
    assert _dig({"model_info": {"llama.context_length": 32768}}) == 32768
    assert _dig({"max_tokens": 8}) is None


def test_observe_overflow_roundtrip():
    observe_overflow("http://127.0.0.1:1234/v1/chat/completions", "m1", 16384)
    assert observed_limit("http://127.0.0.1:1234/v1", "m1") == 16384
    observe_overflow("http://127.0.0.1:1234/v1", "m1", 0)
    assert observed_limit("http://127.0.0.1:1234/v1", "m1") == 16384
    assert observed_limit("http://127.0.0.1:1234/v1", "unknown") is None
