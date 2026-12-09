"""审计 H3/M3：canon 波次单点合并 + 双写对账。"""
from pathlib import Path

import core.canon as canon_mod
import core.refactor as refactor_mod
from core.project_db import get_project_db, progress_content_hash
from utils.progress_io import save_progress_dict, get_db_sync_failure, clear_progress_cache


def _seed_canon_with_person(tmp_path: Path):
    canon = canon_mod.empty_canon()
    canon["persons"].append({"name": "林晚", "aliases": [], "chapters": []})
    canon_mod.save_canon(tmp_path, canon)


def test_wave_canon_merges_all_batches_once(tmp_path, monkeypatch):
    _seed_canon_with_person(tmp_path)
    recon = tmp_path / "02_workspace/reconstructed"
    recon.mkdir(parents=True)
    (recon / "chapter_1.txt").write_text("林晚推门而入。", encoding="utf-8")
    (recon / "chapter_2.txt").write_text("林晚又出现了。", encoding="utf-8")

    saves = {"n": 0}
    orig_save = canon_mod.save_canon

    def counting_save(path, canon):
        saves["n"] += 1
        return orig_save(path, canon)

    monkeypatch.setattr(canon_mod, "save_canon", counting_save)
    succeeded = [
        ({"batch_id": 1}, ["02_workspace/reconstructed/chapter_1.txt"]),
        ({"batch_id": 2}, ["02_workspace/reconstructed/chapter_2.txt"]),
    ]
    refactor_mod._merge_wave_canon(tmp_path, succeeded)
    assert saves["n"] == 1  # 整波只落盘一次
    canon = canon_mod.load_canon(tmp_path)
    assert canon["persons"][0]["chapters"] == ["1", "2"]  # 两批贡献都在


def test_db_reconcile_hash_roundtrip(tmp_path):
    clear_progress_cache()
    progress = {"current_phase": "phase1", "chapters": [{"id": "1"}],
                "run_id": "r1", "usage": {"prompt_tokens": 3}}
    save_progress_dict(tmp_path / "progress.json", progress)
    assert get_db_sync_failure(tmp_path / "progress.json") is None
    db = get_project_db(tmp_path)
    assert db.verify_against_progress(progress) is True
    diverged = dict(progress, current_phase="phase3")
    assert db.verify_against_progress(diverged) is False
    assert progress_content_hash(progress) != progress_content_hash(diverged)
