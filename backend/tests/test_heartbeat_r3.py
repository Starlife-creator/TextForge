"""R3 P3-13 回归：心跳签名必须随批次完成而变化。

旧签名取 progress 不存在的顶层键（batches_done 等恒 None），
phase3 内批次推进不触发历史记录。现在批次状态变化后必须再记。
"""
import asyncio
from pathlib import Path

from routes import pipeline_runner


def test_batch_completion_triggers_new_history_record(monkeypatch):
    records = []
    monkeypatch.setattr(
        pipeline_runner, "_history_record",
        lambda path, progress: records.append(progress["current_phase"]))
    progress = {
        "current_phase": "phase3",
        "batches": [{"batch_id": 1, "status": "running"}],
    }

    async def main():
        task = asyncio.create_task(pipeline_runner._heartbeat_loop(
            Path("x/progress.json"), [progress], interval=0.05))
        try:
            await asyncio.sleep(0.17)
            progress["batches"][0]["status"] = "phase3_done"
            await asyncio.sleep(0.17)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(main())
    assert len(records) >= 2
