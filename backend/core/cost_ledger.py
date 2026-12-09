"""P1-3 事后成本账本：把已累积的 usage 做成可呈现的分批明细。

此前只有全局总量（progress.usage），用户事后查不到「哪一批花了
多少」。重构阶段逐批记账（progress.batch_usage），本模块把它与
全局总量对账成账本：逐批明细 + 阶段明细 + 其余。

R2-04 修订：原账本只有「逐批 + other」两层，诊断/蓝图/缝合全压进
other（实测占 78%）无明细；且 other 用 max(0,…) 钳制，账目不一致
时差额被静默吞掉。现在：
- progress.stage_usage（诊断/蓝图/缝合/canon 抽取/AI 拆章）单列
  为 stages 明细；
- other 只剩未归属的零头；若已归属合计超过总量（数据不一致），
  other 钳到 0 的同时在 discrepancy 里如实记下差额，不再静默。
金额折算由前端按用户单价完成，后端只给 token 数。
"""
from __future__ import annotations


def _tokens(d: object) -> tuple[int, int]:
    if not isinstance(d, dict):
        return 0, 0
    return int(d.get("prompt_tokens", 0) or 0), int(d.get("completion_tokens", 0) or 0)


def build_cost_ledger(progress: dict) -> dict:
    progress = progress or {}
    total_p, total_c = _tokens(progress.get("usage"))
    batches_meta = {str(b.get("batch_id")): b
                    for b in (progress.get("batches") or []) if isinstance(b, dict)}
    rows = []
    sum_p = sum_c = 0
    # R3 P1-12：自然序（数字按数值、其余按字符串）——旧实现纯字符串序，
    # ≥10 批时呈现 1,10,2 乱序
    def _batch_key(kv: tuple) -> tuple:
        s = str(kv[0])
        return (0, int(s), "") if s.isdigit() else (1, 0, s)

    for bid, usage in sorted((progress.get("batch_usage") or {}).items(),
                             key=_batch_key):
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
    stages = []
    for stage, usage in sorted((progress.get("stage_usage") or {}).items()):
        p, c = _tokens(usage)
        sum_p += p
        sum_c += c
        stages.append({"stage": stage, "prompt_tokens": p, "completion_tokens": c})
    other_p, other_c = total_p - sum_p, total_c - sum_c
    discrepancy = {"prompt_tokens": max(0, -other_p),
                   "completion_tokens": max(0, -other_c)}
    return {
        "total": {"prompt_tokens": total_p, "completion_tokens": total_c},
        "batches": rows,
        "stages": stages,
        "other": {"prompt_tokens": max(0, other_p),
                  "completion_tokens": max(0, other_c)},
        "discrepancy": discrepancy,
        "estimated": bool((progress.get("usage") or {}).get("estimated")),
    }
