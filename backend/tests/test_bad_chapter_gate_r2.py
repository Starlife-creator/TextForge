"""R2-08：空章/缺章硬门——BAD 章节不得标 phase3_done 进成品。"""
import asyncio
from types import SimpleNamespace

import pytest

import core.refactor as refactor
from core.api_client import RetryableBusinessError


def _run(monkeypatch, texts, issues):
    async def fake_request(*a, **k):
        return texts, {"prompt_tokens": 1, "completion_tokens": 1}

    monkeypatch.setattr(refactor, "_request_refactor_text", fake_request)
    monkeypatch.setattr(refactor, "_assess_batch", lambda *a, **k: issues)
    progress = {"usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    batch = {"batch_id": 1, "chapter_ids": list(texts), "status": "phase1_done"}
    req = SimpleNamespace(refactor_gates={}, polish_level="off")
    coro = refactor._run_refactor_batch(
        object(), req, ".", ".", "蓝图", progress, batch, "run1",
        {"api_url": "http://x", "model": "m"})
    return coro, batch


def test_empty_chapter_blocked(monkeypatch, tmp_path):
    coro, batch = _run(monkeypatch, {"1": "正文", "2": "   "}, [])
    monkeypatch.setattr(refactor, "_persist_batch_outputs",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("不应落盘")))
    with pytest.raises(RetryableBusinessError, match="空章"):
        asyncio.run(coro)
    assert batch["status"] == "phase1_done"


def test_missing_chapter_blocked(monkeypatch):
    issues = [{"severity": "bad", "code": "missing_chapter",
               "chapter_id": "9", "message": "不在章节表"}]
    coro, batch = _run(monkeypatch, {"1": "正文"}, issues)
    with pytest.raises(RetryableBusinessError, match="缺章"):
        asyncio.run(coro)
    assert batch["status"] == "phase1_done"


def test_healthy_batch_passes(monkeypatch, tmp_path):
    coro, batch = _run(monkeypatch, {"1": "正文"}, [])
    called = {}

    def fake_persist(req, output_path, recon_dir, progress, batch, texts):
        batch["status"] = "phase3_done"
        called["ok"] = True
        return ["f"]

    monkeypatch.setattr(refactor, "_persist_batch_outputs", fake_persist)
    files, issues = asyncio.run(coro)
    assert called["ok"] and files == ["f"]
