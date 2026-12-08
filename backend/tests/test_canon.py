"""#5 人物/伏笔档案最小闭环：持久化、增量更新、按预算注入与 Markdown 渲染回归。"""

from pathlib import Path

import pytest

from core import canon


def _out(tmp_path: Path) -> Path:
    return tmp_path / "book"


# ---------- 持久化 ----------

def test_load_missing_file_returns_empty_skeleton(tmp_path):
    loaded = canon.load_canon(_out(tmp_path))
    assert loaded == {"version": 1, "persons": [], "foreshadows": [], "assets": []}


def test_save_and_load_roundtrip(tmp_path):
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", aliases=("晚晚",), identity="学生",
                        status="未明", chapter="1")
    path = canon.save_canon(_out(tmp_path), c)
    assert path.exists()
    loaded = canon.load_canon(_out(tmp_path))
    assert loaded["persons"][0]["name"] == "苏晚"
    assert loaded["persons"][0]["chapters"] == ["1"]
    assert (_out(tmp_path) / "02_workspace/canon/canon.md").exists()


def test_corrupted_canon_resets_to_empty(tmp_path):
    d = _out(tmp_path) / "02_workspace/canon"
    d.mkdir(parents=True)
    (d / "canon.json").write_text("{bad json", encoding="utf-8")
    assert canon.load_canon(_out(tmp_path))["persons"] == []


# ---------- 人物登记 ----------

def test_upsert_person_merges_aliases_and_appends_chapter_once():
    c = canon.empty_canon()
    p1 = canon.upsert_person(c, name="林深", aliases=("阿深",), chapter="1")
    canon.upsert_person(c, name="林深", aliases=("阿深", "林子"), chapter="1")
    canon.upsert_person(c, name="林深", chapter="3", status="主角")
    assert p1["aliases"] == ["阿深", "林子"]
    assert p1["chapters"] == ["1", "3"]
    assert p1["status"] == "主角"
    assert len(c["persons"]) == 1


def test_upsert_person_rejects_empty_name():
    c = canon.empty_canon()
    with pytest.raises(ValueError):
        canon.upsert_person(c, name="  ")


# ---------- 伏笔登记 ----------

def test_foreshadow_reuses_unresolved_entry_and_resolves_on_callback():
    c = canon.empty_canon()
    f = canon.upsert_foreshadow(c, description="玉佩的来历", chapter="1")
    assert f["planted_chapter"] == "1" and f["status"] == "open"
    again = canon.upsert_foreshadow(c, description="玉佩的来历", chapter="4")
    assert again["id"] == f["id"] and len(c["foreshadows"]) == 1
    canon.upsert_foreshadow(c, description="玉佩的来历", status="resolved",
                             resolved_chapter="9")
    assert again["status"] == "resolved"
    assert again["resolved_chapter"] == "9"


# ---------- 批次增量更新 ----------

def test_apply_batch_appends_chapter_only_for_known_person():
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", chapter="1")
    canon.upsert_person(c, name="陈默", chapter="2")
    canon.apply_batch(c, "3", "苏晚推门而入，屋里空无一人。")
    suwan = next(p for p in c["persons"] if p["name"] == "苏晚")
    chenmo = next(p for p in c["persons"] if p["name"] == "陈默")
    assert suwan["chapters"] == ["1", "3"]
    assert chenmo["chapters"] == ["2"]


# ---------- 预算注入 ----------

def test_context_empty_when_canon_empty():
    assert canon.build_canon_context(canon.empty_canon()) == ""


def test_context_prioritizes_keyword_match_then_resident_entries():
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", chapter="1")
    canon.upsert_person(c, name="路人甲", chapter="2")
    canon.upsert_foreshadow(c, description="玉佩的来历", chapter="1")
    text = canon.build_canon_context(c, keywords=("苏晚",))
    # 命中条目排在常驻条目之前
    assert text.index("苏晚") < text.index("路人甲")
    assert "玉佩" in text


def test_context_truncates_to_budget():
    c = canon.empty_canon()
    for i in range(20):
        canon.upsert_person(c, name=f"人物{i}号", chapter=str(i))
    text = canon.build_canon_context(c, budget_chars=120)
    assert len(text) <= 120 + len("【人物档案（仅用于保持称谓与状态一致，不要复述进正文）】")
    # R2-01：常驻人物按最近出场排序，预算内先注入最近出场者（原登记顺序断言已 superseded）
    assert "人物19号" in text


# ---------- Markdown 渲染 ----------

def test_markdown_sections_and_entry_lines():
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", aliases=("晚晚",), identity="学生", chapter="1")
    canon.upsert_foreshadow(c, description="玉佩", chapter="1")
    md = canon.render_markdown(c)
    assert "## 人物表" in md and "## 伏笔表" in md
    assert "苏晚" in md and "晚晚" in md
    assert "玉佩" in md and "未回收" in md


# ---------- R2-01：注入预算分块 / 排序 / 已回收不注入 ----------

def _big_canon(n_persons=35, n_open=20, n_resolved=5):
    c = canon.empty_canon()
    for i in range(1, n_persons + 1):
        canon.upsert_person(
            c, name=f"人物{i:02d}", identity="某门派弟子，负责门内账目与往来文书核对",
            status="在门中任职，行动如常，偶有外出办事", chapter=str(i))
    for i in range(1, n_open + 1):
        canon.upsert_foreshadow(c, description=f"伏笔{i:02d}：某件旧物的来历尚未揭晓",
                                planted_chapter=str(i))
    for i in range(1, n_resolved + 1):
        canon.upsert_foreshadow(c, description=f"旧伏笔{i:02d}：早年悬案已有答案",
                                planted_chapter="1", resolved_chapter="3")
    return c


def test_context_foreshadows_not_starved_by_persons():
    c = _big_canon()
    text = canon.build_canon_context(c, current_chapter=30)
    injected_open = [f for f in c["foreshadows"]
                     if f["status"] != "resolved" and f["description"] in text]
    # 修复前实测 0/25（R2-01）；修复后未回收伏笔应有可观注入
    assert len(injected_open) >= 5
    assert len(text) <= canon.CANON_BUDGET_CHARS


def test_context_resolved_foreshadows_not_injected_by_default():
    c = _big_canon()
    text = canon.build_canon_context(c, current_chapter=30)
    for f in c["foreshadows"]:
        if f["status"] == "resolved":
            assert f["description"] not in text


def test_context_exited_persons_demoted():
    c = canon.empty_canon()
    canon.upsert_person(c, name="早死者", status="已死亡", chapter="1")
    canon.upsert_person(c, name="活跃者", status="在京城活动", chapter="9")
    text = canon.build_canon_context(c)
    assert text.index("活跃者") < text.index("早死者")


def test_context_persons_sorted_by_recency():
    c = canon.empty_canon()
    canon.upsert_person(c, name="旧人物", chapter="1")
    canon.upsert_person(c, name="新人物", chapter="30")
    text = canon.build_canon_context(c)
    assert text.index("新人物") < text.index("旧人物")


# ---------- R2-11：chapters 瘦身 / 归档 / ID 计数器 ----------

def test_appearances_tracked_without_unbounded_chapters():
    c = canon.empty_canon()
    p = canon.upsert_person(c, name="主角", chapter="1")
    for i in range(2, 31):
        canon.apply_batch(c, str(i), "主角再次登场")
    assert p["appearances"] == 30
    assert p["first_chapter"] == "1" and p["last_chapter"] == "30"
    assert len(p["chapters"]) <= 3
    line = canon._person_line(p)
    assert "共30次" in line and len(line) < 80


def test_resolved_overflow_archived_on_save(tmp_path):
    c = canon.empty_canon()
    for i in range(1, 16):
        canon.upsert_foreshadow(c, description=f"已回收伏笔{i}", planted_chapter="1",
                                resolved_chapter=str(i))
    canon.save_canon(tmp_path, c)
    active = [f for f in c["foreshadows"] if f["status"] == "resolved"]
    assert len(active) == canon.ARCHIVE_RESOLVED_KEEP
    import json
    archive = json.loads((tmp_path / "02_workspace" / "canon" / "canon_archive.json")
                         .read_text(encoding="utf-8"))
    assert len(archive["foreshadows"]) == 5
    # 编号继续递增不与归档条目碰撞
    canon.upsert_foreshadow(c, description="全新伏笔", planted_chapter="20")
    ids = [f["id"] for f in c["foreshadows"]]
    assert len(ids) == len(set(ids))
