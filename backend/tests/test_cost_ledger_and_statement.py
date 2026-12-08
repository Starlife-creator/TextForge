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
