"""P1-4 AI 参与声明：由本次运行的真实记录派生一份如实声明。

边界（审计④明确）：只做**如实标注**辅助，不做任何规避标注。
声明内容全部来自 progress 的实测记录（模式、模型、闸门、用量、
起止时间），不编造人工参与比例之类的数字。随成品交付：
finalize 写出独立 .txt；EPUB 导出时作为首页内嵌。
"""
from __future__ import annotations

_MODE_LABELS = {
    "full_rewrite": "全量重构（AI 逐章重写正文）",
    "fidelity": "保真修订（以原文为底，AI 做有限修订）",
    "fix_gaps": "断层修补（AI 仅修补勾选的断层）",
    "reskin": "换皮重构（按映射表替换人名/设定后重写）",
}


def _model_names(progress: dict) -> list[str]:
    names = []
    main = (progress.get("api_config") or {}).get("model")
    if main:
        names.append(str(main))
    for v in (progress.get("models") or {}).values():
        if isinstance(v, str):
            names.append(v)
        elif isinstance(v, dict) and v.get("model"):
            names.append(str(v["model"]))
    return sorted(set(names))


def build_ai_statement(progress: dict) -> str:
    mode = _MODE_LABELS.get(progress.get("refactor_mode") or "full_rewrite",
                            "AI 辅助重构")
    chapters = [c for c in (progress.get("chapters") or [])
                if not c.get("is_virtual")]
    models = _model_names(progress)
    lines = [
        "AI 参与声明",
        "=" * 40,
        "",
        "本作品的本版本由作者使用本地工具 TextForge（文炼工坊）对原稿",
        "进行 AI 辅助重构后生成，处理过程如下，如实声明：",
        "",
        f"- 重构方式：{mode}",
        f"- 涉及章节：{len(chapters)} 章",
        f"- 使用模型：{'、'.join(models) if models else '见运行配置'}",
    ]
    if progress.get("started_at"):
        lines.append(f"- 开始时间：{progress['started_at']}")
    if progress.get("finished_at"):
        lines.append(f"- 完成时间：{progress['finished_at']}")
    gates = progress.get("refactor_gates") or {}
    human = []
    if gates.get("require_chapter_accept"):
        human.append("逐章人工验收")
    if progress.get("blueprint_confirmed"):
        human.append("蓝图经人工确认")
    lines.append(f"- 人工环节：{'、'.join(human) if human else '阶段闸门由作者控制'}")
    usage = progress.get("usage") or {}
    if usage:
        lines.append(f"- 模型调用量：输入 {usage.get('prompt_tokens', 0)} / "
                     f"输出 {usage.get('completion_tokens', 0)} tokens")
    lines += [
        "",
        "说明：正文由 AI 模型在作者原稿基础上生成/改写，作者对发布",
        "内容负责。投稿平台如对 AI 辅助范围有具体要求，请按其规则",
        "如实勾选/标注，不要删除本声明中与事实相符的内容。",
    ]
    return "\n".join(lines) + "\n"
