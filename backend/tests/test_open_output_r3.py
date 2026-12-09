"""R3 P3-03 回归：/api/open_output 只许打开已知输出目录。

旧实现任意目录都拉起文件管理器，绕过 /api/system/open 的
白名单口径。现限定当前 run 输出目录或历史注册表中的目录。
"""
import asyncio
import os

import pytest
from fastapi import HTTPException

from routes import state
from routes.control import open_output


def test_arbitrary_directory_rejected(tmp_path):
    state.current_output_path = None
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(open_output({"output_path": str(tmp_path)}))
    assert excinfo.value.status_code == 400


def test_current_output_directory_allowed(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(
        "subprocess.Popen", lambda args: opened.append(args))
    if hasattr(os, "startfile"):
        # Windows 走 os.startfile：只记调用，不真拉起文件管理器。
        monkeypatch.setattr(os, "startfile", lambda path: opened.append(path))
    state.current_output_path = str(tmp_path)
    try:
        result = asyncio.run(open_output({"output_path": str(tmp_path)}))
    finally:
        state.current_output_path = None
    assert result == {"status": "opened"}
    assert opened and str(tmp_path) in opened[0]
