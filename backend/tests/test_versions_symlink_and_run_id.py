"""审计 L3/L5：_check_run_id 统一语义 + 版本恢复拒绝符号链接。"""
import os

import pytest
from fastapi import HTTPException

from core import versions
from routes import state


def test_check_run_id_control_semantics():
    state.current_run_id = "run-A"
    state.pipeline_running = False
    state.check_run_id("run-A")  # 一致：放行
    with pytest.raises(HTTPException) as ei:
        state.check_run_id("run-B")  # 停机也拦（控制语义）
    assert ei.value.status_code == 409


def test_check_run_id_chapter_semantics():
    state.current_run_id = "run-A"
    state.pipeline_running = False
    state.check_run_id("run-B", only_when_running=True)  # 停机不拦
    state.pipeline_running = True
    with pytest.raises(HTTPException):
        state.check_run_id("run-B", only_when_running=True)
    state.pipeline_running = False


def test_restore_rejects_symlink(tmp_path):
    if os.name == "nt":
        pytest.skip("符号链接创建需权限，Windows 跳过")
    out = tmp_path / "proj"
    (out / "03_final").mkdir(parents=True)
    (out / "03_final" / "a.txt").write_text("成品", encoding="utf-8")
    versions.snapshot(out, novel_name="v1")
    root = versions._versions_root(out)
    ver = next(p for p in root.iterdir() if p.is_dir())
    outside = tmp_path / "outside.txt"
    outside.write_text("外部内容", encoding="utf-8")
    (ver / "link.txt").symlink_to(outside)
    with pytest.raises(ValueError):
        versions.restore(out, ver.name)
