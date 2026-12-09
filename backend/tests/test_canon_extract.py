"""P1-1：canon 自动抽取解析/并入/推进 + 台账注入升级。"""
import asyncio

import core.canon as canon


def test_parse_extract_with_fence_and_junk():
    raw = '好的，这是结果：\n```json\n{"new_persons":[{"name":"沈砚","aliases":["砚哥"],' \
          '"identity":"账房","status":"潜伏"}],' \
          '"new_foreshadows":[{"description":"账本缺了一页"}],' \
          '"resolved_foreshadows":[],"person_updates":[]}\n```'
    ex = canon.parse_canon_extract(raw)
    assert ex is not None
    assert ex["new_persons"][0]["name"] == "沈砚"
    assert ex["new_foreshadows"][0]["description"] == "账本缺了一页"


def test_parse_extract_garbage_returns_none():
    assert canon.parse_canon_extract("没有任何 JSON") is None
    assert canon.parse_canon_extract("") is None


def test_apply_extract_full_cycle():
    c = canon.empty_canon()
    canon.upsert_foreshadow(c, description="玉佩的来历未明", planted_chapter="1")
    ex = {
        "new_persons": [{"name": "沈砚", "aliases": [], "identity": "账房", "status": "潜伏"}],
        "person_updates": [],
        "new_foreshadows": [{"description": "账本缺了一页"}],
        "resolved_foreshadows": [{"description": "玉佩的来历"}],
    }
    stats = canon.apply_canon_extract(c, ex, "7")
    assert stats == {"new_persons": 1, "person_updates": 0,
                     "new_foreshadows": 1, "resolved_foreshadows": 1,
                     "pending_updates": 0,
                     "relation_updates": 0, "assets": 0,
                     "skipped_foreshadows": 0}
    f = next(x for x in c["foreshadows"] if "玉佩" in x["description"])
    assert f["status"] == "resolved" and f["resolved_chapter"] == "7"
    p = c["persons"][0]
    assert p["name"] == "沈砚" and p["chapters"] == ["7"]


def test_apply_extract_person_update():
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", chapter="1")
    stats = canon.apply_canon_extract(
        c, {"person_updates": [{"name": "苏晚", "status": "已暴露身份"}]}, "9")
    assert stats["person_updates"] == 1
    assert c["persons"][0]["status"] == "已暴露身份"


def test_context_marks_overdue_foreshadow():
    c = canon.empty_canon()
    canon.upsert_foreshadow(c, description="断剑的来历", planted_chapter="2")
    text = canon.build_canon_context(c, current_chapter=40)
    assert "已埋设38章未回收" in text


def test_extract_updates_with_mocked_llm(monkeypatch):
    import contextlib

    async def fake_call(client, api_url, payload, emit, run_id, **kw):
        return ('{"new_persons":[{"name":"阿箬","identity":"丫鬟","status":""}],'
                '"new_foreshadows":[],"resolved_foreshadows":[],"person_updates":[]}',
                {"prompt_tokens": 1, "completion_tokens": 1}, 0)

    @contextlib.asynccontextmanager
    async def fake_client(req, api_url=None, api_key=None):
        yield object()

    monkeypatch.setattr("core.api_client.call_with_retry", fake_call)
    monkeypatch.setattr("core.api_client.make_httpx_client", fake_client)
    req = type("R", (), {"models": {}, "api_url": "https://x/v1/chat/completions",
                         "api_key": "k", "model": "m", "proxy": None,
                         "ssl_verify": True})()
    ex, usage = asyncio.run(canon.extract_canon_updates(
        req, {"3": "阿箬端着茶进来。"}, canon.empty_canon()))
    assert ex is not None and ex["new_persons"][0]["name"] == "阿箬"
    # R2-04：usage 回传供记账（原先被丢弃）
    assert usage == {"prompt_tokens": 1, "completion_tokens": 1}


# ---------- R2-03：identity 放开 / status 历史 / 待确认队列 ----------

def test_identity_update_not_frozen():
    c = canon.empty_canon()
    canon.upsert_person(c, name="沈砚", identity="沈家账房", chapter="1")
    canon.apply_canon_extract(
        c, {"person_updates": [{"name": "沈砚", "identity": "皇室遗孤", "status": "身份暴露"}]}, "12")
    p = c["persons"][0]
    assert p["identity"] == "皇室遗孤"
    assert p["status"] == "身份暴露"


def test_status_history_append_only():
    c = canon.empty_canon()
    canon.upsert_person(c, name="沈砚", status="左臂受伤；持有账册；与苏晚结盟", chapter="1")
    canon.apply_canon_extract(
        c, {"person_updates": [{"name": "沈砚", "status": "被追捕"}]}, "5")
    p = c["persons"][0]
    assert p["status"] == "被追捕"
    history = [h["status"] for h in p["status_history"]]
    assert "左臂受伤；持有账册；与苏晚结盟" in history and "被追捕" in history


def test_alias_reported_new_person_no_duplicate_no_rollback():
    c = canon.empty_canon()
    canon.upsert_person(c, name="沈砚", aliases=("砚哥",), status="潜伏中", chapter="1")
    canon.apply_canon_extract(c, {"person_updates": [{"name": "沈砚", "status": "伤愈"}]}, "3")
    stats = canon.apply_canon_extract(
        c, {"new_persons": [{"name": "砚哥", "aliases": [], "identity": "", "status": "潜伏中"}]}, "5")
    assert len(c["persons"]) == 1
    assert stats["new_persons"] == 0
    assert c["persons"][0]["status"] == "伤愈"  # 旧状态不得回滚


def test_unknown_update_goes_to_pending_queue():
    c = canon.empty_canon()
    stats = canon.apply_canon_extract(
        c, {"person_updates": [{"name": "沈先生", "status": "现身"}]}, "5")
    assert stats["pending_updates"] == 1
    assert c["pending_updates"][0]["name"] == "沈先生"


# ---------- R2-02：ID 化回收 / partial / 多命中拦截 / 同义查重 ----------

def test_resolve_by_id_despite_synonym_rewrite():
    c = canon.empty_canon()
    canon.upsert_foreshadow(c, description="玉佩的来历未明", planted_chapter="1")
    stats = canon.apply_canon_extract(
        c, {"resolved_foreshadows": [{"id": "f1"}]}, "20")
    assert stats["resolved_foreshadows"] == 1
    assert c["foreshadows"][0]["status"] == "resolved"


def test_partial_then_full_resolution_advances_chapter():
    c = canon.empty_canon()
    canon.upsert_foreshadow(c, description="暗线的幕后主使", planted_chapter="1")
    canon.apply_canon_extract(
        c, {"resolved_foreshadows": [{"id": "f1", "partial": True}]}, "10")
    f = c["foreshadows"][0]
    assert f["status"] == "partial" and f["resolved_chapter"] == "10"
    canon.apply_canon_extract(c, {"resolved_foreshadows": [{"id": "f1"}]}, "25")
    assert f["status"] == "resolved" and f["resolved_chapter"] == "25"
    assert f["resolved_chapters"] == ["10", "25"]


def test_ambiguous_description_does_not_auto_advance():
    c = canon.empty_canon()
    for d in ("玉佩的来历未明", "玉佩的身世成谜", "玉佩的原主人"):
        canon.upsert_foreshadow(c, description=d, planted_chapter="1")
    stats = canon.apply_canon_extract(
        c, {"resolved_foreshadows": [{"description": "玉佩"}]}, "9")
    assert stats["resolved_foreshadows"] == 0
    assert all(f["status"] == "open" for f in c["foreshadows"])


def test_synonym_new_foreshadow_deduped():
    c = canon.empty_canon()
    canon.upsert_foreshadow(c, description="玉佩的来历未明", planted_chapter="1")
    stats = canon.apply_canon_extract(
        c, {"new_foreshadows": [{"description": "玉佩来历未明"}]}, "4")
    assert stats["new_foreshadows"] == 0
    assert len(c["foreshadows"]) == 1


# ---------- R2 §3.1：relations / assets 最小台账 ----------

def test_relation_updates_survive_unrelated_status_change():
    c = canon.empty_canon()
    canon.upsert_person(c, name="苏晚", chapter="1")
    canon.upsert_person(c, name="沈砚", chapter="1")
    canon.apply_canon_extract(
        c, {"relation_updates": [{"name": "苏晚", "target": "沈砚", "type": "结盟"}]}, "5")
    canon.apply_canon_extract(
        c, {"relation_updates": [{"name": "苏晚", "target": "沈砚", "type": "反目"}]}, "9")
    canon.apply_canon_extract(
        c, {"person_updates": [{"name": "苏晚", "status": "左臂受伤"}]}, "10")
    p = next(x for x in c["persons"] if x["name"] == "苏晚")
    rel = p["relations"]["沈砚"]
    assert rel["type"] == "反目"
    assert [h["type"] for h in rel["history"]] == ["结盟", "反目"]
    assert "沈砚:反目" in canon.build_canon_context(c)


def test_assets_ledger_roundtrip():
    c = canon.empty_canon()
    stats = canon.apply_canon_extract(
        c, {"new_assets": [{"name": "半本账册", "holder": "沈砚", "status": "缺后半部"}]}, "5")
    assert stats["assets"] == 1
    canon.apply_canon_extract(
        c, {"asset_updates": [{"name": "半本账册", "holder": "苏晚", "status": ""}]}, "8")
    a = c["assets"][0]
    assert a["holder"] == "苏晚" and a["chapter"] == "8"
    assert "半本账册" in canon.render_markdown(c)
