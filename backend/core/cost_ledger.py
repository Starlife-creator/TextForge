"""P1-3 事后成本账本：把已累积的 usage 做成可呈现的分批明细。

此前只有全局总量（progress.usage），用户事后查不到「哪一批花了
多少」。重构阶段逐批记账（progress.batch_usage），本模块把它与
全局总量对账成账本：逐批明细 + 其余阶段（诊断/缝合等）合计。
金额折算由前端按用户单价完成，后端只给 token 数。
"""
from __future__ import annotations


def _tokens(d: object) -> tuple[int, int]:
    if not isinstance(d, dict):
        return 0, 0
    return int(d.get("prompt_tokens", 0) or 0), int(d.get("completion_tokens", 0) or 0)


def build_cost_ledger(progress: dict) -> dict:
    total_p, total_c = _tokens((progress or {}).get("usage"))
    batches_meta = {str(b.get("batch_id")): b
                    for b in (progress.get("batches") or []) if isinstance(b, dict)}
    rows = []
    sum_p = sum_c = 0
    for bid, usage in sorted((progress.get("batch_usage") or {}).items(),
                             key=lambda kv: str(kv[0])):
        p, c = _tokens(usage)
        sum_p += p
        sum_c += c
        meta = batches_meta.get(str(bid)) or {}
        rows.append({
            "batch_id": bid,
            "chapter_ids": [str(x) for x in (meta.get("chapter_ids") or [])],
            "prompt_tokens": p,
            "completion_tokens": c,
        })
    return {
        "total": {"prompt_tokens": total_p, "completion_tokens": total_c},
        "batches": rows,
        "other": {"prompt_tokens": max(0, total_p - sum_p),
                  "completion_tokens": max(0, total_c - sum_c)},
    }
