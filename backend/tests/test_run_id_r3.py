"""R3 P3-02 回归：run_id 校验口径守卫。

缺失 run_id 运行中放行但必须留告警（e2e 接管窗口的既定取舍）；
带错 run_id 仍 409；带对放行；未运行时缺失不告警。
"""
import logging

import pytest
from fastapi import HTTPException

from routes import state


@pytest.fixture(autouse=True)
def _restore_state():
    old_running, old_rid = state.pipeline_running, state.current_run_id
    yield
    state.pipeline_running, state.current_run_id = old_running, old_rid


def test_missing_run_id_while_running_warns_but_passes(caplog):
    state.pipeline_running = True
    state.current_run_id = "run-1"
    with caplog.at_level(logging.WARNING, logger="textforge"):
        state.check_run_id(None)  # 不得抛
    assert any("未带 run_id" in r.message for r in caplog.records)


def test_wrong_run_id_rejected_right_one_passes():
    state.pipeline_running = True
    state.current_run_id = "run-1"
    with pytest.raises(HTTPException) as excinfo:
        state.check_run_id("run-999")
    assert excinfo.value.status_code == 409
    state.check_run_id("run-1")


def test_missing_run_id_when_idle_is_silent(caplog):
    state.pipeline_running = False
    state.current_run_id = None
    with caplog.at_level(logging.WARNING, logger="textforge"):
        state.check_run_id(None)
    assert not [r for r in caplog.records if "未带 run_id" in r.message]
