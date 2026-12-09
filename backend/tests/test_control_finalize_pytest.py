"""R3 P5-02（时间盒内部分）：编排层 pytest 级用例。

此前 control.py 15% / finalize.py 18% 覆盖，编排层只靠
40 分钟级 e2e 守。此处以直接调用端点函数 + 假 req 的
方式覆盖：pause/resume/stop 的事件语义、split/fix 闸门
的阶段守卫与落盘、phase4_finalize 的单文件成品组装。
phase3 波内落盘的假 LLM 夹具仍待后续（见 R3 未落地）。
"""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from core.finalize import phase4_finalize
from routes import control, state


@pytest.fixture(autouse=True)
def _restore_state():
    old = {
        "output": state.current_output_path,
        "run_id": state.current_run_id,
        "running": state.pipeline_running,
        "stop": state.stop_requested,
    }
    state.current_run_id = None
    state.pipeline_running = False
    state.stop_requested = False
    yield
    state.current_output_path = old["output"]
    state.current_run_id = old["run_id"]
    state.pipeline_running = old["running"]
    state.stop_requested = old["stop"]
    state.pause_event.set()
    for ev in (state.split_confirm, state.fix_review_confirm,
               state.accept_confirm, state.qc_confirm,
               state.blueprint_confirmed):
        ev.clear()


def _write_progress(tmp_path, phase, **extra):
    progress = {"current_phase": phase, "chapters": [], "batches": [],
                "novel_name": "测试书"}
    progress.update(extra)
    (tmp_path / "progress.json").write_text(
        json.dumps(progress, ensure_ascii=False), encoding="utf-8")
    state.current_output_path = str(tmp_path)
    return progress


# ---------- pause / resume / stop ----------

def test_pause_resume_stop_event_semantics():
    async def main():
        state.pause_event.set()
        assert (await control.pause(None)) == {"status": "paused"}
        assert not state.pause_event.is_set()
        assert (await control.resume(None)) == {"status": "running"}
        assert state.pause_event.is_set()
        state.pause_event.clear()
        assert (await control.stop(None)) == {"status": "stopping"}
        assert state.stop_requested is True
        # stop 必须解除全部闸门等待，否则流水线卡在等待循环
        assert state.pause_event.is_set()
        assert state.split_confirm.is_set()
        assert state.fix_review_confirm.is_set()
        assert state.accept_confirm.is_set()
        assert state.qc_confirm.is_set()
    asyncio.run(main())


# ---------- split / fix 闸门 ----------

def test_split_confirm_phase_guard(tmp_path):
    async def main():
        _write_progress(tmp_path, "phase1")
        with pytest.raises(HTTPException) as ei:
            await control.split_confirm({})
        assert ei.value.status_code == 409
        _write_progress(tmp_path, "phase0_confirm")
        assert (await control.split_confirm({})) == {"status": "confirmed"}
        assert state.split_confirm.is_set()
    asyncio.run(main())


def test_fix_confirm_persists_fix_list_and_caps(tmp_path):
    async def main():
        _write_progress(tmp_path, "phase1_fixreview")
        res = await control.fix_confirm({"fix_list": ["g1", "g2"]})
        assert res == {"status": "confirmed", "fix_list": ["g1", "g2"]}
        saved = json.loads((tmp_path / "progress.json").read_text(encoding="utf-8"))
        assert saved["fix_list"] == ["g1", "g2"]
        assert state.fix_review_confirm.is_set()
        # P3-17 封顶：超条数直接 422
        with pytest.raises(HTTPException) as ei:
            await control.fix_confirm({"fix_list": ["x"] * 5001})
        assert ei.value.status_code == 422
    asyncio.run(main())


def test_gate_endpoints_require_active_run(tmp_path):
    async def main():
        state.current_output_path = None
        with pytest.raises(HTTPException) as ei:
            await control.split_confirm({})
        assert ei.value.status_code == 409
    asyncio.run(main())


# ---------- phase4 finalize ----------

def test_phase4_finalize_single_file_txt(tmp_path):
    recon = tmp_path / "02_workspace" / "reconstructed"
    recon.mkdir(parents=True)
    (recon / "chapter_1.txt").write_text("第一章正文。", encoding="utf-8")
    (recon / "chapter_2.txt").write_text("第二章正文。", encoding="utf-8")
    progress = {
        "novel_name": "测试书",
        "chapters": [
            {"id": "1", "filename": "chapter_1.txt"},
            {"id": "2", "filename": "chapter_2.txt"},
        ],
        "batches": [],
    }
    req = SimpleNamespace(input_format="txt", input_mode="single_file",
                          rich_text=False, author="", export_epub=False)
    phase4_finalize(tmp_path, progress, req)
    final = tmp_path / "03_final" / "测试书_重构终稿.txt"
    assert final.is_file()
    body = final.read_text(encoding="utf-8")
    assert "第一章正文。" in body and "第二章正文。" in body


def test_phase4_finalize_missing_chapter_raises(tmp_path):
    progress = {
        "novel_name": "测试书",
        "chapters": [{"id": "9", "filename": "chapter_9.txt"}],
        "batches": [],
    }
    req = SimpleNamespace(input_format="txt", input_mode="single_file",
                          rich_text=False, author="", export_epub=False)
    with pytest.raises(FileNotFoundError):
        phase4_finalize(tmp_path, progress, req)
