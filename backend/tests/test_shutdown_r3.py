"""R3 P3-15 回归：停机端点口径守卫。

运行中非 force 必须 409 拒绝；空闲停机走优雅路径后才退出
（此处以假 _exit 截获，避免真退出测试进程）。
"""
import asyncio
import os

import pytest
from fastapi import HTTPException

from routes import state
from routes.system import system_shutdown


@pytest.fixture(autouse=True)
def _restore_state():
    old = (state.pipeline_running, state.pipeline_task,
           state.current_output_path, state.stop_requested)
    yield
    (state.pipeline_running, state.pipeline_task,
     state.current_output_path, state.stop_requested) = old


def test_running_without_force_rejected():
    state.pipeline_running = True
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(system_shutdown({}))
    assert excinfo.value.status_code == 409


def test_idle_shutdown_exits_after_grace(monkeypatch):
    exits = []
    monkeypatch.setattr(os, "_exit", lambda code: exits.append(code))
    state.pipeline_running = False
    state.pipeline_task = None
    state.current_output_path = None

    async def main():
        result = await system_shutdown({})
        await asyncio.sleep(0.8)
        return result

    result = asyncio.run(main())
    assert result == {"status": "stopping"}
    assert exits == [0]
