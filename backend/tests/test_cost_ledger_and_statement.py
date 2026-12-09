"""P1-3/P1-4：成本账本对账 + AI 参与声明派生。"""
from core.cost_ledger import build_cost_ledger
from core.ai_statement import build_ai_statement


def test_cost_ledger_reconciles():
    progress = {
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        "batch_usage": {"1": {"prompt_tokens": 400, "completion_tokens": 200},
                        "2": {"prompt_tokens": 300, "completion_tokens": 100}},
        "batches": [{"batch_id": 1, "chapter_ids": ["1", "2"]},
                    {"batch_id": 2, "chapter_ids": ["3"]}],
    }
    led = build_cost_ledger(progress)
    assert led["total"] == {"prompt_tokens": 1000, "completion_tokens": 500}
    assert led["batches"][0]["chapter_ids"] == ["1", "2"]
    assert led["other"] == {"prompt_tokens": 300, "completion_tokens": 200}


def test_cost_ledger_empty():
    led = build_cost_ledger({})
    assert led["batches"] == [] and led["total"]["prompt_tokens"] == 0


def test_ai_statement_from_records():
    progress = {
        "refactor_mode": "fidelity",
        "chapters": [{"id": "1"}, {"id": "2"}, {"id": "3", "is_virtual": True}],
        "api_config": {"model": "deepseek-chat"},
        "models": {"refactor": {"model": "qwen-max"}},
        "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        "blueprint_confirmed": True,
    }
    text = build_ai_statement(progress)
    assert "保真修订" in text
    assert "deepseek-chat" in text and "qwen-max" in text
    assert "2 章" in text  # 虚拟章不计
    assert "蓝图经人工确认" in text


def test_cost_ledger_stage_breakdown_and_discrepancy():
    from core.cost_ledger import build_cost_ledger
    progress = {
        "usage": {"prompt_tokens": 1000, "completion_tokens": 800},
        "batch_usage": {"1": {"prompt_tokens": 400, "completion_tokens": 300}},
        "stage_usage": {
            "diagnose": {"prompt_tokens": 200, "completion_tokens": 150},
            "canon": {"prompt_tokens": 100, "completion_tokens": 90},
        },
        "batches": [{"batch_id": 1, "chapter_ids": ["1"]}],
    }
    led = build_cost_ledger(progress)
    stages = {s["stage"]: s for s in led["stages"]}
    assert stages["canon"]["prompt_tokens"] == 100
    assert led["other"] == {"prompt_tokens": 300, "completion_tokens": 260}
    assert led["discrepancy"] == {"prompt_tokens": 0, "completion_tokens": 0}
    # 归属合计超过总量：差额如实标记，不再被 max(0,…) 静默吞掉
    progress["batch_usage"]["1"] = {"prompt_tokens": 5000, "completion_tokens": 10}
    led = build_cost_ledger(progress)
    assert led["other"]["prompt_tokens"] == 0
    # 已归属 5000+200+100=5300 vs 总量 1000 → 差额 4300
    assert led["discrepancy"]["prompt_tokens"] == 4300
