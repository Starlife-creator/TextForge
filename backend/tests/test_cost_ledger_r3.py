"""R3 账本修复回归（P1-12）。"""
from core.cost_ledger import build_cost_ledger


def test_p1_12_batches_in_natural_order():
    progress = {
        "usage": {"prompt_tokens": 60, "completion_tokens": 0},
        "batch_usage": {str(i): {"prompt_tokens": 10, "completion_tokens": 0}
                        for i in (1, 2, 10)},
        "batches": [],
    }
    rows = build_cost_ledger(progress)["batches"]
    assert [r["batch_id"] for r in rows] == ["1", "2", "10"]
