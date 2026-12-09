"""R3 P5-04：canon 注入的预算挤压场景。

build_canon_context 的内层选择器（分块预留/第二轮互借/
资产截断）此前是覆盖盲区，与 R2-01「伏笔被人物块饿死」
同类风险。此处以人物+伏笔+资产同时超预算的场景断言
各块最低保留与总长纪律。
"""
from core import canon

P_HEADER = "【人物档案"
F_HEADER = "【伏笔档案"
A_HEADER = "【地点物品台账"


def _busy_canon(person_count=12, foreshadow_count=12):
    c = canon.empty_canon()
    for i in range(person_count):
        canon.upsert_person(
            c, name=f"人物{i}号", identity="身份" * 10,
            status="活跃", chapter=str(i + 1))
    for i in range(foreshadow_count):
        canon.upsert_foreshadow(
            c, description=f"伏笔{i}号：一件没有回收的旧事，细节绵长" + "细" * 10,
            chapter=str(i + 1))
    return c


def test_both_blocks_survive_squeeze():
    """人物与伏笔同时超预算：两块都必须出现（伏笔不被饿死，
    R2-01 回归），且总长守预算。"""
    c = _busy_canon()
    text = canon.build_canon_context(c, budget_chars=600)
    assert P_HEADER in text and F_HEADER in text
    assert "伏笔" in text.split(F_HEADER, 1)[1]
    assert len(text) <= 600


def test_tiny_budget_still_returns_fitting_prefix():
    c = _busy_canon()
    text = canon.build_canon_context(c, budget_chars=160)
    assert len(text) <= 160


def test_single_long_person_line_borrows_idle_budget():
    """单个人物行超过人物块首轮 cap（预算-伏笔预留）但小于
    总预算：P1-03 的第二轮互借必须把它救回来（旧实现以
    「首轮非空」为借用前提，整块饿死）。"""
    c = canon.empty_canon()
    canon.upsert_person(c, name="长档案者", identity="身" * 260,
                        status="活跃", chapter="1")
    canon.upsert_foreshadow(c, description="一枚旧印章的下落", chapter="1")
    canon.upsert_foreshadow(c, description="城门守卫的真实身份", chapter="2")
    text = canon.build_canon_context(c, budget_chars=500)
    assert "长档案者" in text
    assert len(text) <= 500


def test_assets_get_remainder_and_keep_most_recent():
    """资产块只用剩余预算，截断时保留最近变更者（P1-09）。"""
    c = _busy_canon(person_count=3, foreshadow_count=3)
    for i in range(10):
        canon.upsert_asset(c, name=f"物件{i}号", holder="人物0号",
                           chapter=str(i + 1))
    text = canon.build_canon_context(c, budget_chars=600)
    assert len(text) <= 600
    if A_HEADER in text:
        assert "物件9号" in text  # 最近变更必须在保留集内
        assert "物件0号" not in text  # 最旧的先被截断


def test_resolved_foreshadow_needs_keyword_hit():
    """已回收伏笔默认不注入（哪怕预算充裕），命中关键词才进。"""
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", chapter="1")
    canon.upsert_foreshadow(c, description="断剑的来历", chapter="1")
    f = c["foreshadows"][0]
    f["status"] = "resolved"
    f["resolved_chapter"] = "3"
    plain = canon.build_canon_context(c, budget_chars=2000)
    assert "断剑" not in plain
    hit = canon.build_canon_context(c, keywords=("断剑",), budget_chars=2000)
    assert "断剑" in hit
