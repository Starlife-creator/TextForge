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
                     "new_foreshadows": 1, "resolved_foreshadows": 1}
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
    ex = asyncio.run(canon.extract_canon_updates(
        req, {"3": "阿箬端着茶进来。"}, canon.empty_canon()))
    assert ex is not None and ex["new_persons"][0]["name"] == "阿箬"
