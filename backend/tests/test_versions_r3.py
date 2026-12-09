"""R3 P2-13 回归：版本已满 10 时恢复最旧版本不得失败。

旧顺序是先 snapshot（其 prune 先删最旧版本）再 copytree 目标，
恢复最旧版本必抛 FileNotFoundError。现在先把目标复制到
_versions 之外的临时区保全，再做恢复前快照。
"""
import os
import time
from pathlib import Path

import pytest

from core.versions import restore


def test_p3_06_dot_version_id_rejected(tmp_path):
    """version_id="." 旧黑名单校验可绕过、把 _versions 根当版本
    还原污染成品目录；白名单下必须拒绝且成品原样保留。"""
    final_dir = tmp_path / "03_final"
    final_dir.mkdir()
    (final_dir / "novel.txt").write_text("当前成品", encoding="utf-8")
    v = tmp_path / "_versions" / "20260101_000000_v1"
    v.mkdir(parents=True)
    (v / "old.txt").write_text("旧版", encoding="utf-8")
    with pytest.raises(ValueError):
        restore(tmp_path, ".")
    with pytest.raises(ValueError):
        restore(tmp_path, "..")
    with pytest.raises(ValueError):
        restore(tmp_path, "不存在的版本")
    assert (final_dir / "novel.txt").read_text(encoding="utf-8") == "当前成品"
    # 合法 id 仍可恢复
    result = restore(tmp_path, "20260101_000000_v1")
    assert result["restored"] == "20260101_000000_v1"
    assert (final_dir / "old.txt").read_text(encoding="utf-8") == "旧版"


def test_restore_oldest_when_versions_full(tmp_path):
    final_dir = tmp_path / "03_final"
    final_dir.mkdir()
    (final_dir / "novel.txt").write_text("当前成品", encoding="utf-8")
    root = tmp_path / "_versions"
    root.mkdir()
    base = time.time() - 100000
    ids = []
    for i in range(10):
        d = root / f"20260101_0000{i:02d}_old{i}"
        d.mkdir()
        (d / "novel.txt").write_text(f"版本{i}内容", encoding="utf-8")
        os.utime(d, (base + i * 100, base + i * 100))
        ids.append(d.name)
    result = restore(tmp_path, ids[0])
    assert result["restored"] == ids[0]
    assert (final_dir / "novel.txt").read_text(encoding="utf-8") == "版本0内容"
    # 恢复动作本身可回退：恢复前快照应存在
    assert result["snapshot_before_restore"]
    assert Path(tmp_path, "_versions",
                result["snapshot_before_restore"]).is_dir()
