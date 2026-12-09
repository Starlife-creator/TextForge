"""P2-1 去 AI 味专项工序：交付前一道「只改味、不动剧情」的文风处理。

现有质检是结构性的（元话术/占位/塌缩），处理不了文风层问题：
模板腔、句式过分工整、书面化表达不自然。本工序按分级提示词让
模型只做表达层修订，并用 validate_polish 做保真校验——章节集合、
篇幅区间、关键人名存续任一不过就整批放弃、保留原文，绝不让
「去味」变成「改剧情」。
"""
from __future__ import annotations

import logging

logger = logging.getLogger("textforge")

#: 篇幅保真区间：去味只动表达，成稿长度偏离原文超过这个区间视为改写过度。
LENGTH_RATIO_MIN = 0.6
LENGTH_RATIO_MAX = 1.4

_LEVEL_HINTS = {
    "light": "轻度：只处理最明显的模板腔与重复句式，改动面尽量小。",
    "standard": "标准：处理模板腔、工整排比、书面化僵硬表达与不自然的过渡词，让文风更像真人写作。",
}

POLISH_PROMPT = """你是一名中文小说语言编辑。下面是一批已经定稿的章节，
请只做「去 AI 味」处理：{level_hint}

铁律（违反任何一条都算失败）：
- 只改表达，不动剧情：事件、人物、对话含义、数字、专有名词一字不改其事实；
- 不增删情节、不合并/拆分章节、不改变叙事顺序；
- 保持每章的大致篇幅与分段节奏。

处理目标：
- 去掉模板腔与 AI 元话术式的表达；
- 打破过分工整的排比与等长句式，长短句自然错落；
- 把书面化、翻译腔的表达改成自然的中文叙述。

输出要求：按原顺序输出全部章节，章节之间用单独一行 ===CHAPTER_BREAK=== 分隔，
不要输出任何解释或标题。

原文：
{body}
"""


def validate_polish(original: dict, polished: dict, *,
                    names: tuple | list = ()) -> list[str]:
    """保真校验：返回问题列表，空列表表示可采用。"""
    issues: list[str] = []
    if set(polished) != set(original):
        issues.append("章节集合不一致（增删或丢失章节）")
        return issues
    for cid, orig in original.items():
        new = polished[cid] or ""
        if not orig:
            continue
        ratio = len(new) / max(1, len(orig))
        if not (LENGTH_RATIO_MIN <= ratio <= LENGTH_RATIO_MAX):
            issues.append(f"第{cid}章篇幅偏离过大（{ratio:.2f}）")
        for name in names:
            if name and name in orig and name not in new:
                issues.append(f"第{cid}章关键人名丢失：{name}")
    return issues


async def polish_chapter_texts(client: object, req: object, ep: dict,
                               chapter_texts: dict, run_id: str,
                               *, level: str = "standard",
                               names: tuple | list = ()) -> tuple:
    """对一批章节做去味处理。成功返回 (polished, usage)；
    调用失败或保真校验不过返回 (None, usage_or_None)，调用方保留原文。"""
    from core.api_client import call_with_retry
    from core.refactor import _split_refactored_by_chapters
    chapter_ids = list(chapter_texts)
    if not chapter_ids:
        return None, None
    body = "\n\n===CHAPTER_BREAK===\n\n".join(chapter_texts[c] for c in chapter_ids)
    prompt = (POLISH_PROMPT
              .replace("{level_hint}", _LEVEL_HINTS.get(level, _LEVEL_HINTS["standard"]))
              .replace("{body}", body))
    # R3 P2-09：旧 payload 无 max_tokens 且温度写死 0.4——整批去味
    # 输出量与整批正文同级，服务端默认上限（1024/4096 常见）一旦
    # 截断，保真校验必不过、整批白花钱保留原文；温度则使该阶段
    # 成为全流水线唯一不受用户配置管辖的调用。现按正文 token
    # 估算设输出预留，温度读 req.temperatures.polish（旧 req
    # 无此字段时回退 0.4，即原写死值）。
    from core.budget import output_token_reserve
    from utils.tokens import estimate_tokens
    temps = getattr(req, "temperatures", None)
    payload = {"model": ep["model"],
               "messages": [{"role": "user", "content": prompt}],
               "temperature": getattr(temps, "polish", 0.4),
               "max_tokens": output_token_reserve(estimate_tokens(body)),
               "stream": True}
    parsed: dict = {}

    def _validate(text: str) -> None:
        parsed["chapters"] = _split_refactored_by_chapters(text, chapter_ids)

    try:
        _result, usage, _attempt = await call_with_retry(
            client, ep["api_url"], payload, None, run_id, validate=_validate)
    except Exception as e:
        logger.warning(f"[polish] 去味调用失败（保留原文）: {str(e)[:160]}")
        return None, None
    polished = parsed.get("chapters") or {}
    issues = validate_polish(chapter_texts, polished, names=names)
    if issues:
        logger.warning(f"[polish] 保真校验未过（保留原文）: {issues[:5]}")
        return None, usage
    return polished, usage
