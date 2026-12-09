"""第三轮审计（R3）canon/账本修复的回归用例。

每条用例对应审计报告 ~/workspace/repo-audits/textforge-audit-r3.md 的编号。
"""
import json
from pathlib import Path

from core import canon as C


def _write_canon(tmp_path: Path, data: dict) -> Path:
    d = tmp_path / "02_workspace" / "canon"
    d.mkdir(parents=True)
    (d / "canon.json").write_text(json.dumps(data, ensure_ascii=False),
                                  encoding="utf-8")
    return tmp_path


def test_p1_05_stale_next_fid_realigned_on_load(tmp_path):
    """存量 next_fid 偏小时 load 必须与最大编号对齐，否则新伏笔 ID 碰撞。"""
    _write_canon(tmp_path, {
        "version": 1, "persons": [], "assets": [],
        "next_fid": 3,
        "foreshadows": [{"id": "f5", "description": "存量伏笔",
                         "status": "open", "planted_chapter": "1",
                         "resolved_chapter": None, "resolved_chapters": []}],
    })
    loaded = C.load_canon(tmp_path)
    assert loaded["next_fid"] == 5
    C.upsert_foreshadow(loaded, description="新伏笔甲", planted_chapter="2")
    C.upsert_foreshadow(loaded, description="新伏笔乙", planted_chapter="2")
    ids = [f["id"] for f in loaded["foreshadows"]]
    assert len(ids) == len(set(ids)), ids


def test_p1_08_dirty_foreshadow_and_asset_dropped_on_load(tmp_path):
    """缺 description 的伏笔/缺 name 的资产必须在 load 时丢弃，
    否则 build_canon_context / render_markdown 抛 KeyError 打断流水线。"""
    _write_canon(tmp_path, {
        "version": 1, "persons": [], "next_fid": 1,
        "foreshadows": [
            {"id": "f1", "status": "open"},  # 缺 description
            "不是对象",
            {"id": "f2", "description": "正常伏笔", "status": "open",
             "planted_chapter": "1", "resolved_chapter": None,
             "resolved_chapters": []},
        ],
        "assets": [
            {"holder": "沈砚"},  # 缺 name
            {"name": "青铜钥匙", "holder": "沈砚", "status": "",
             "chapter": "1"},
        ],
    })
    loaded = C.load_canon(tmp_path)
    assert [f["id"] for f in loaded["foreshadows"]] == ["f2"]
    assert [a["name"] for a in loaded["assets"]] == ["青铜钥匙"]
    # 不抛即达标
    C.build_canon_context(loaded, current_chapter=3)
    C.render_markdown(loaded)


def test_p1_04_archive_write_failure_keeps_overflow_in_main(tmp_path, monkeypatch):
    """归档写入失败时，溢出的已回收伏笔必须留在主档，不得先删后写静默丢失。"""
    real_write = C.atomic_write_json

    def failing_write(path, data, **kw):
        if Path(path).name == "canon_archive.json":
            raise OSError("模拟磁盘满")
        return real_write(path, data, **kw)

    monkeypatch.setattr(C, "atomic_write_json", failing_write)
    c = C.empty_canon()
    for i in range(12):
        C.upsert_foreshadow(c, description=f"伏笔{i}", planted_chapter="1",
                            resolved_chapter="2")
    C.save_canon(tmp_path, c)
    saved = json.loads((tmp_path / "02_workspace" / "canon" / "canon.json")
                       .read_text(encoding="utf-8"))
    assert len(saved["foreshadows"]) == 12


def test_p1_04_corrupt_archive_backed_up_not_overwritten(tmp_path):
    """归档文件损坏时必须改名备份再新建，不许空表覆盖历史归档。"""
    d = tmp_path / "02_workspace" / "canon"
    d.mkdir(parents=True)
    (d / "canon_archive.json").write_text("{坏文件", encoding="utf-8")
    c = C.empty_canon()
    for i in range(12):
        C.upsert_foreshadow(c, description=f"伏笔{i}", planted_chapter="1",
                            resolved_chapter="2")
    C.save_canon(tmp_path, c)
    names = [p.name for p in d.iterdir()]
    assert any(n.startswith("canon_archive.json.corrupt-") for n in names), names
    archive = json.loads((d / "canon_archive.json").read_text(encoding="utf-8"))
    assert len(archive["foreshadows"]) == 2


def test_p1_07_asset_holder_change_counts_in_stats():
    """经 new_assets 更新既有资产持有者必须计入 stats——调用方
    （refactor._extract_wave_canon）按 any(stats.values()) 决定是否
    save_canon，不计数即不落盘、变更静默丢失。"""
    c = C.empty_canon()
    C.upsert_asset(c, name="青铜钥匙", holder="沈砚", chapter="1")
    stats = C.apply_canon_extract(c, {
        "new_assets": [{"name": "青铜钥匙", "holder": "苏晚", "status": ""}],
    }, "2")
    assert stats["assets"] == 1
    assert c["assets"][0]["holder"] == "苏晚"


def test_p1_01_pending_replayed_when_person_registered_later():
    """先到的未命中更新进队列；人物随后以别名登记时必须回放，
    不得像旧实现那样永久丢失且队列永不清空。"""
    c = C.empty_canon()
    C.apply_canon_extract(c, {
        "person_updates": [{"name": "沈先生", "identity": "军师",
                            "status": "已投敌"}],
    }, "5")
    assert len(c["pending_updates"]) == 1
    C.apply_canon_extract(c, {
        "new_persons": [{"name": "沈砚", "aliases": ["沈先生"],
                         "identity": "", "status": ""}],
    }, "6")
    person = c["persons"][0]
    assert person["status"] == "已投敌"
    assert person["identity"] == "军师"
    assert c["pending_updates"] == []
    # 队列内容对用户可见
    C.apply_canon_extract(c, {
        "person_updates": [{"name": "无名氏", "identity": "", "status": "潜伏"}],
    }, "7")
    assert "待确认更新" in C.render_markdown(c)


def test_p1_01_pending_capped_and_deduped():
    """未命中条目持续入队时必须封顶，不得随波次无界膨胀。"""
    c = C.empty_canon()
    for i in range(60):
        C.apply_canon_extract(c, {
            "person_updates": [{"name": f"路人{i}", "identity": "",
                                "status": "x"}],
        }, str(i))
    assert len(c["pending_updates"]) <= C.PENDING_UPDATES_LIMIT


def test_p1_03_first_round_wiped_block_can_borrow_idle_budget():
    """人物行 274 字 > 人物 cap 220（预算 400）首轮全灭时，必须能借用
    伏笔块的闲置额度（伏笔只用 54 字）；旧守卫使人物整块饿死。"""
    c = C.empty_canon()
    long_status = "身世坎坷" * 30  # 人物行 > 220 字
    C.upsert_person(c, name="沈砚", identity="军师", status=long_status,
                    chapter="1")
    C.upsert_foreshadow(c, description="短伏笔", planted_chapter="1")
    out = C.build_canon_context(c, budget_chars=400, current_chapter=2)
    assert "沈砚" in out
    assert len(out) <= 400


def test_p1_06_same_scene_different_token_not_swallowed():
    """「少年在山洞里发现一把锈剑」与「…一封密信」是两条独立伏笔
    （sim=0.727），0.6 阈值会误杀；收紧后必须都登记。"""
    c = C.empty_canon()
    C.upsert_foreshadow(c, description="少年在山洞里发现一把锈剑",
                        planted_chapter="1")
    stats = C.apply_canon_extract(c, {
        "new_foreshadows": [{"description": "少年在山洞里发现一封密信"}],
    }, "2")
    assert stats["new_foreshadows"] == 1
    assert len(c["foreshadows"]) == 2
    # 真正的同义重复仍应拦截且计入 skipped
    stats = C.apply_canon_extract(c, {
        "new_foreshadows": [{"description": "少年在山洞里发现一把锈剑"}],
    }, "3")
    assert stats["new_foreshadows"] == 0
    assert stats["skipped_foreshadows"] == 1


def test_p1_09_latest_relation_not_crowded_out():
    """5 条关系时注入必须包含最近变化的那条，而非插入序前 4 条。"""
    c = C.empty_canon()
    C.upsert_person(c, name="沈砚", chapter="1")
    for i in range(1, 6):
        C.apply_canon_extract(c, {
            "relation_updates": [{"name": "沈砚", "target": f"对象{i}",
                                  "type": "结盟"}],
        }, str(i))
    line = C._person_line(c["persons"][0])
    assert "对象5" in line


def test_p1_10_status_history_visible_in_markdown():
    """旧状态必须能在 canon.md 查到（此前只存 JSON、用户无从待查）。"""
    c = C.empty_canon()
    C.upsert_person(c, name="沈砚", status="旧状态甲", chapter="1")
    C.upsert_person(c, name="沈砚", status="新状态乙", chapter="2")
    md = C.render_markdown(c)
    assert "旧状态甲" in md and "新状态乙" in md
    # 历史不进注入上下文（避免占预算）
    assert "旧状态甲" not in C.build_canon_context(c, current_chapter=3)


def test_p1_11_exited_detection_segment_prefix():
    assert C._is_exited({"status": "已死亡"}) is True
    assert C._is_exited({"status": "左臂受伤；已经退场"}) is True
    # 能力/道具名含「死亡」不得误判退场
    assert C._is_exited({"status": "获得死亡之瞳后实力大增"}) is False
    assert C._is_exited({"status": "持有死亡笔记，行踪成谜"}) is False


def test_p1_13_upsert_cannot_downgrade_partial_to_open():
    c = C.empty_canon()
    C.upsert_foreshadow(c, description="玉佩之谜", planted_chapter="1")
    C.upsert_foreshadow(c, description="玉佩之谜", status="partial")
    entry = C.upsert_foreshadow(c, description="玉佩之谜")  # 默认 open
    assert entry["status"] == "partial"


def test_p1_05_non_numeric_next_fid_tolerated(tmp_path):
    """next_fid 被手改成非数字时 load 不抛、按存量最大编号重建。"""
    _write_canon(tmp_path, {
        "version": 1, "persons": [], "assets": [],
        "next_fid": "abc",
        "foreshadows": [{"id": "f2", "description": "存量伏笔",
                         "status": "open", "planted_chapter": "1",
                         "resolved_chapter": None, "resolved_chapters": []}],
    })
    loaded = C.load_canon(tmp_path)
    assert loaded["next_fid"] == 2
    C.upsert_foreshadow(loaded, description="新伏笔", planted_chapter="2")
    assert loaded["foreshadows"][-1]["id"] == "f3"
