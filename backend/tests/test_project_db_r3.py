"""R3 P3-05 回归：路径身份统一 resolve 规范化。

同一目录经真实路径与符号链接路径必须拿到同一个 ProjectDB
实例；旧 _norm_dir_key 不解链接会分裂出两个连接并发写同一 DB。
"""
import pytest

from core.project_db import _norm_dir_key, get_project_db


def test_p3_14_file_char_len_cached_by_mtime_and_size(tmp_path):
    """未变更文件第二次统计不得再读盘；内容变更（mtime/size 变）
    必须重新计算。整表重写改增量记未落地，此为作用域内优化。"""
    from core.project_db import _CHAR_LEN_CACHE, _file_char_len

    f = tmp_path / "chapter_1.txt"
    f.write_text("正文内容一二三", encoding="utf-8")
    _CHAR_LEN_CACHE.clear()
    assert _file_char_len(f) == 7
    assert len(_CHAR_LEN_CACHE) == 1
    # 篡改缓存值后同键命中，证明第二次走缓存而非读盘
    key = next(iter(_CHAR_LEN_CACHE))
    _CHAR_LEN_CACHE[key] = 999
    assert _file_char_len(f) == 999
    # 内容变更 → 键失效 → 重新读盘得到新长度
    f.write_text("改后正文一二三四五六", encoding="utf-8")
    assert _file_char_len(f) == 10
    _CHAR_LEN_CACHE.clear()


def test_p3_04_corrupt_db_self_heals_from_progress(tmp_path):
    """DB 字节损坏后 ensure_hydrated 必须自愈（隔离坏文件 +
    从 progress.json 回灌），旧实现直接抛 DatabaseError 永久 500。"""
    import json as _json

    from core.project_db import ProjectDB

    out = tmp_path / "out"
    out.mkdir()
    progress = {
        "novel_name": "测试书",
        "chapters": [{"id": "1", "title": "第一章"}],
        "batches": [{"batch_id": 1, "chapter_ids": ["1"],
                     "status": "phase3_done"}],
    }
    (out / "progress.json").write_text(
        _json.dumps(progress, ensure_ascii=False), encoding="utf-8")
    db_file = out / ".tfproj.db"
    db_file.write_bytes(b"\x89PNG not a database at all" * 10)
    db = ProjectDB(out)
    assert db.ensure_hydrated() is True
    assert db.get_meta("_progress_stamp") is not None
    corrupt = list(out.glob(".tfproj.db.corrupt-*"))
    assert corrupt, "损坏文件应被改名隔离留痕"
    # 二次调用命中指纹 O(1) 返回，不再报错
    assert db.ensure_hydrated() is True


def test_symlink_and_real_path_share_one_db_instance(tmp_path):
    real = tmp_path / "real_out"
    real.mkdir()
    link = tmp_path / "link_out"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("当前环境不允许创建符号链接")
    assert _norm_dir_key(real) == _norm_dir_key(link)
    assert get_project_db(real) is get_project_db(link)
    assert get_project_db(str(real)) is get_project_db(str(link) + "/")
