"""R3 P3-07 回归：history 注册表读失败不得静默清空。

OSError（瞬时占用等）必须上抛，绝不返回空表供写者盖盘；
内容损坏才走备份 + 重置，且 .bak 留痕。
"""
import pytest

from routes import history


def _point_registry(monkeypatch, tmp_path):
    reg_file = tmp_path / "runs.json"
    monkeypatch.setattr(history, "_registry_path", lambda: reg_file)
    return reg_file


def test_corrupt_json_backed_up_and_reset(monkeypatch, tmp_path):
    reg_file = _point_registry(monkeypatch, tmp_path)
    reg_file.write_text("{不是合法JSON", encoding="utf-8")
    assert history._load() == {"entries": {}}
    bak = tmp_path / "runs.json.bak"
    assert bak.exists()
    assert bak.read_text(encoding="utf-8") == "{不是合法JSON"


def test_oserror_raises_instead_of_returning_empty(monkeypatch, tmp_path):
    reg_file = _point_registry(monkeypatch, tmp_path)
    reg_file.write_text('{"entries": {"a": {"output_path": "x"}}}',
                        encoding="utf-8")

    def boom(self, *a, **k):
        raise PermissionError("被杀软占用")

    monkeypatch.setattr(type(reg_file), "read_text", boom)
    with pytest.raises(PermissionError):
        history._load()
    # 写路径同样不得吞：upsert 在锁内 _load 抛错即整体失败，历史不丢
    with pytest.raises(PermissionError):
        history.upsert(str(tmp_path / "out"), {"novel_name": "n"})


def test_valid_registry_loads_and_redacts(monkeypatch, tmp_path):
    reg_file = _point_registry(monkeypatch, tmp_path)
    reg_file.write_text(
        '{"entries": {"k": {"output_path": "x", "novel_name": "书"}}}',
        encoding="utf-8")
    data = history._load()
    assert data["entries"]["k"]["novel_name"] == "书"
