"""R3 P2-19 回归：提示词文本哈希门禁。

登记哈希与各阶段来源模块的长字符串集合现算哈希必须一致；
改提示词未同步登记（并 bump 版本）时 verify 必须能检出。
"""
import core.prompt_registry as registry


def test_registered_hashes_match_current_prompt_texts():
    assert registry.verify_prompt_hashes() == []


def test_tampered_registration_is_detected(monkeypatch):
    fake = dict(registry.PROMPT_TEXT_HASHES)
    fake["stitch"] = "0" * 16
    monkeypatch.setattr(registry, "PROMPT_TEXT_HASHES", fake)
    assert registry.verify_prompt_hashes() == ["stitch"]


def test_all_stages_have_source_files_and_hashes():
    for stage in registry.STAGES:
        assert registry.STAGE_SOURCE_FILES.get(stage)
        assert len(registry.PROMPT_TEXT_HASHES.get(stage, "")) == 16
