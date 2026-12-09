"""R3 P1-02 回归：单章重生成的 LLM 消耗必须入账。

旧实现把 call_with_retry 返回的 usage 直接丢弃，账本里查不到
验收环节反复驳回重写的花费。现在应并入 progress.usage 总量，
并在 stage_usage["regen"] 单列。
"""
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import core.api_client as api_client
import core.refactor as refactor


def _req():
    return SimpleNamespace(
        context_window=128000,
        temperatures=SimpleNamespace(refactor=0.7),
        refactor_mode="full_rewrite",
        author_style="",
        forbidden_canon=[],
        name_map={},
        fix_list=[],
        refactor_gates={},
    )


def test_regen_usage_recorded_in_progress(tmp_path, monkeypatch):
    out = tmp_path / "out"
    split = out / "02_workspace/split"
    split.mkdir(parents=True)
    (split / "1.txt").write_text("原文内容。" * 100, encoding="utf-8")
    (out / "Story_Bible.md").write_text("蓝图" * 100, encoding="utf-8")
    progress = {
        "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                  "estimated": False},
        "chapters": [{"id": "1", "title": "第一章",
                      "split_file": "02_workspace/split/1.txt",
                      "is_empty": False}],
        "batches": [{"batch_id": 1, "chapter_ids": ["1"],
                     "status": "phase3_done"}],
        "batch_qc": {"1": []},
    }
    (out / "progress.json").write_text(
        json.dumps(progress, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(
        refactor, "pick_endpoint",
        lambda req, phase: {"model": "m", "api_url": "http://x",
                            "api_key": "k"})

    @asynccontextmanager
    async def _fake_client(req, api_url=None, api_key=None):
        yield object()

    async def _fake_call(client, url, payload, emit, run_id, max_retries=2):
        return ("重写后的正文。" * 100,
                {"prompt_tokens": 700, "completion_tokens": 300}, None)

    monkeypatch.setattr(api_client, "make_httpx_client", _fake_client)
    monkeypatch.setattr(api_client, "call_with_retry", _fake_call)

    new_text = asyncio.run(refactor.regen_single_chapter(_req(), out, "1"))
    assert "重写后的正文" in new_text

    disk = json.loads((out / "progress.json").read_text(encoding="utf-8"))
    assert disk["usage"]["prompt_tokens"] == 800
    assert disk["usage"]["completion_tokens"] == 350
    assert disk["stage_usage"]["regen"] == {
        "prompt_tokens": 700, "completion_tokens": 300}
    # 账本能对上：总量 = 既有 + regen 单列
    from core.cost_ledger import build_cost_ledger
    ledger = build_cost_ledger(disk)
    assert ledger["total"]["prompt_tokens"] == 800
    assert {"stage": "regen", "prompt_tokens": 700,
            "completion_tokens": 300} in ledger["stages"]
    assert Path(out, "02_workspace/reconstructed/chapter_1.txt").exists()
