"""R3 stitch 修复回归（P2-07 起，后续条目续加）。"""
import asyncio

from core.stitch import _segment_already_applied, stitch_pipeline


def test_p2_07_tail_patch_with_shorter_replacement_recognized():
    """尾部补丁已应用且 replacement 变短：新文本长度 < 原始 end，
    旧判定恒返回 False、续跑误报哈希不匹配；必须识别为已应用。"""
    original = "前" * 100 + "原文结尾十字"  # 长 110
    patch = {"start": 100, "end": 110, "replacement": "新尾巴"}
    applied = original[:100] + "新尾巴"  # 长 103 < end=110
    assert _segment_already_applied(applied, patch) is True
    # 未应用的原文必须判 False
    assert _segment_already_applied(original, patch) is False


def test_p2_08_missing_virtual_file_degrades_instead_of_crashing(tmp_path):
    """虚拟章重构稿缺失时 merge 必须降级记录、不得穿透整轮：
    旧实现 FileNotFoundError 直接打断 stitch_pipeline。"""
    progress = {
        "batches": [],
        "chapters": [{"id": "1", "hash": ""}],
        "virtual_chapter_map": [
            {"virtual_id": "1_0", "original_id": "1", "order": 0},
        ],
    }
    asyncio.run(stitch_pipeline(
        tmp_path, progress, None, {}, lambda *a, **k: None, None, 1000))
    assert progress["stitch_virtual_done"] == []
    failures = progress.get("stitch_failures") or []
    assert any(f["boundary"] == "virtual-merge:1" for f in failures)


def test_p2_07_longer_replacement_still_recognized():
    patch = {"start": 5, "end": 8, "replacement": "替换后的长文本"}
    applied = "01234" + "替换后的长文本" + "剩余部分"
    assert _segment_already_applied(applied, patch) is True
