"""R2-07：波内单批失败时，同波已完成批次必须已落盘，续跑不重复计费。"""
import asyncio
import contextlib
from types import SimpleNamespace

import core.refactor as refactor
from utils.progress_io import read_progress, save_progress_dict


def _setup(tmp_path, monkeypatch):
    out = tmp_path / "book"
    (out / "02_workspace" / "reconstructed").mkdir(parents=True)
    (out / "Story_Bible.md").write_text("蓝图" * 60, encoding="utf-8")
    progress = {
        "current_phase": "phase3-1",
        "chapters": [{"id": "1", "split_file": "x"}, {"id": "2", "split_file": "y"}],
        "batches": [
            {"batch_id": 1, "chapter_ids": ["1"], "status": "phase1_done"},
            {"batch_id": 2, "chapter_ids": ["2"], "status": "phase1_done"},
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0},
    }
    ppath = out / "progress.json"
    save_progress_dict(ppath, progress)

    req = SimpleNamespace(
        output_path=str(out), context_window=8000, refactor_gates={},
        author_style="", temperatures=SimpleNamespace(stitch=0.3, refactor=0.7),
        max_concurrency=2, batch_interval_sec=0, compare_output=False,
        chapter_snapshots=False)

    monkeypatch.setattr("core.api_client.pick_endpoint",
                        lambda req, phase: {"api_url": "http://x", "api_key": "k",
                                            "model": "m"})

    @contextlib.asynccontextmanager
    async def fake_client(req, api_url=None, api_key=None):
        yield object()

    monkeypatch.setattr("core.api_client.make_httpx_client", fake_client)

    async def fake_batch(client, req, output_path, recon_dir, blueprint,
                         progress, batch, run_id, ep, *, continuity=""):
        if batch["batch_id"] == 2:
            raise RuntimeError("boom")
        batch["status"] = "phase3_done"
        progress.setdefault("batch_usage", {})["1"] = {
            "prompt_tokens": 10, "completion_tokens": 10}
        return ["02_workspace/reconstructed/chapter_1.txt"], []

    monkeypatch.setattr(refactor, "_run_refactor_batch", fake_batch)
    monkeypatch.setattr(refactor, "_merge_wave_canon", lambda *a, **k: None)

    async def fake_extract(*a, **k):
        return None

    monkeypatch.setattr(refactor, "_extract_wave_canon", fake_extract)

    async def fake_stitch(*a, **k):
        return None

    monkeypatch.setattr(refactor, "stitch_pipeline", fake_stitch)
    return req, progress, ppath


def test_wave_failure_keeps_completed_batch_on_disk(tmp_path, monkeypatch):
    req, progress, ppath = _setup(tmp_path, monkeypatch)
    with __import__("pytest").raises(RuntimeError, match="boom"):
        asyncio.run(refactor.phase3_refactor_stitch(req, progress, ppath, "run1"))
    disk = read_progress(ppath)
    b1 = next(b for b in disk["batches"] if b["batch_id"] == 1)
    assert b1["status"] == "phase3_done"
    assert disk["batch_usage"]["1"]["prompt_tokens"] == 10
