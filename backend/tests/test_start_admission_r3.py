"""R3 P3-01 回归（e2e 实测后修订口径）。

原设计在 start 准入侧对「上一轮 task 未收尾」硬 409，
e2e 实测误伤合法快速重跑（stop 后立即同目录再 start 的
探针，out13）。现口径：准入侧放行，覆盖风险由
run_pipeline 的 finally 双重守卫承担（已被接管时跳过
全局状态清理 + 跳过 progress 整份落盘）。

本用例断言准入侧行为：上一轮 task 尚未 done 时 start
仍被接受并接管 current_run_id。
"""
import asyncio

from models.start_request import StartRequest
from routes import state
from routes.start import start


def test_start_admitted_while_previous_task_finishing(tmp_path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    src = src_dir / "book.txt"
    src.write_text("正文内容。" * 100, encoding="utf-8")
    req = StartRequest(
        input_mode="single_file", input_path=str(src),
        output_path=str(tmp_path / "out"), input_format="txt",
        api_url="http://localhost:1234/v1", model="m",
        context_window=8000,
    )

    async def main():
        state.pipeline_running = False
        state.current_run_id = "old-run"
        state.pipeline_task = asyncio.create_task(asyncio.sleep(60))
        try:
            result = await start(req)
            assert result["status"] == "started"
            assert result["run_id"] != "old-run"
            assert state.current_run_id == result["run_id"]
        finally:
            if state.pipeline_task is not None:
                state.pipeline_task.cancel()
            state.pipeline_task = None
            state.pipeline_running = False

    asyncio.run(main())
