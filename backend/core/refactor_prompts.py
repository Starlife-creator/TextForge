"""重构提示词簇（自 core/refactor.py 拆出，R2 §3.2 巨型文件拆分
第一步）：分隔符纠正回调、四种重构模式的提示词构建与渲染辅助。

纯字符串构建，无 IO；core.refactor 再导出主要入口以兼容既有
import 路径（regression_test / test_units）。
"""
import logging
import re

from core.refactor_context import CANON_MARK, CONTINUITY_MARK, STORY_MEMO_MARK

logger = logging.getLogger("textforge")


def _break_feedback(n_chapters: int):
    """生成 on_retry 钩子：把「分隔符数量不符」的具体错因写回下一次请求。

    没有它时重试是完全相同的 prompt，模型不知道自己多了 2 个分隔符，
    只能碰运气 —— 同一批 22:31 蒙对、22:55 又错，10 分钟白跑。
    """
    need = max(0, n_chapters - 1)

    def hook(payload: dict, exc: Exception) -> None:
        got = None
        m = re.search(r"实际\s*(\d+)\s*个", str(exc))
        if m:
            got = int(m.group(1))
        if got is None:
            tail = (f"上一次输出不符合格式要求：{str(exc)[:200]}\n"
                    f"本批共 {n_chapters} 章，请只输出 {need} 个 ===CHAPTER_BREAK===。")
        else:
            delta = need - got
            direction = "删除多余的" if delta < 0 else "补上缺少的"
            tail = (f"你上一次的输出**不合格**：本批共 {n_chapters} 章，只需要 {need} 个 "
                    f"`===CHAPTER_BREAK===`，你却输出了 {got} 个（多了 {-delta} 个）。\n"
                    f"请重新完整输出一遍：{direction} {abs(delta)} 个分隔符；\n"
                    f"特别注意原文里的「第N章」标题要**原样保留在正文里**，"
                    f"不要额外用 ===CHAPTER_BREAK=== 重复标注。\n"
                    f"除正文外不要输出任何其它内容。")
        payload.setdefault("messages", []).append({"role": "user", "content": tail})
        # 纠错轮稍微降一点温度，避免又陷入同一种错误模式
        if "temperature" in payload:
            payload["temperature"] = max(0.0, min(payload["temperature"], 0.5))
        logger.info(f"[phase3] 注入分隔符纠正提示：{tail.splitlines()[0][:120]}")

    return hook


def _build_refactor_prompt(mode, blueprint, author_style, batch_content, *,
                           forbidden_canon=(), name_map=None, fix_list=(), gates=None,
                           n_chapters=1, continuity="", story_memo="", canon_context=""):
    """按重构档位选择提示词。缺省/未知 mode 一律回退 full_rewrite（原行为）。
    档位提示词构建后，若启用了任何「保护门」(lock_names/lock_plot/inject_forbidden)，
    追加一段强制规则；全关时完全不加，旧行为不变。

    n_chapters：本批实际章数，必须传真实值 —— 分隔条数契约（_common_tail）依赖它。
    continuity：上一批结尾片段，只用于跨批文风衔接。
    story_memo：上一批诊断摘要，只用于人物状态与已知事实的一致性。
    canon_context：#5 人物/伏笔档案条目，只用于称谓/状态/伏笔连续性。
    """
    n_chapters = max(1, int(n_chapters or 1))
    mode = mode or "full_rewrite"
    blocks = []
    if story_memo:
        blocks.append(
            f"{STORY_MEMO_MARK}\n{story_memo}\n\n"
            "【事实一致性要求】以上摘要只用于保持人物状态、称谓与已知事实一致；"
            "不要照抄、不要复述、不要把它当作待处理正文。\n"
        )
    if canon_context:
        blocks.append(
            f"{CANON_MARK}\n{canon_context}\n\n"
            "【档案一致性要求】以上档案只用于保持人物称谓、状态与伏笔连续；"
            "不要照抄、不要复述，也不要剧透未回收伏笔的安排。\n"
        )
    if continuity:
        blocks.append(
            f"{CONTINUITY_MARK}\n{continuity}\n\n"
            "【衔接要求】以上内容只用于保持称谓、语气和未回收伏笔的连续；"
            "不要复述、不要续写、不要把它当作待处理正文。\n"
        )
    carryover_block = ("\n".join(blocks) + "\n") if blocks else ""
    if mode == "fidelity":
        prompt = _prompt_fidelity(blueprint, author_style, batch_content, forbidden_canon,
                                  gates, n_chapters, carryover_block)
    elif mode == "fix_gaps":
        prompt = _prompt_fix_gaps(blueprint, author_style, batch_content, forbidden_canon,
                                  fix_list, gates, n_chapters, carryover_block)
    elif mode == "reskin":
        prompt = _prompt_reskin(blueprint, author_style, batch_content, name_map,
                                n_chapters, carryover_block)
    else:
        prompt = _prompt_full_rewrite(blueprint, author_style, batch_content,
                                      n_chapters, carryover_block)
    gate_block = _render_gate_rules(gates, forbidden_canon)
    if gate_block:
        prompt += "\n\n【本次已启用的保护门（强制遵守）】\n" + gate_block
    return prompt


def _render_gate_rules(gates, forbidden_canon):
    """把已开启的提示词级保护门渲染为追加规则段。全关返回空字符串（不改旧行为）。"""
    gates = gates or {}
    rules = []
    if gates.get("lock_names"):
        rules.append("- 锁定人名、地名与专有名词：一律原样保留，不得改动、替换或省略（确需调整请另用 *改动说明* 标注）。")
    if gates.get("lock_plot"):
        rules.append("- 锁定剧情骨架与关键事件顺序：不得增删、重排关键情节，仅优化表述与过渡。")
    if gates.get("inject_forbidden"):
        items = [x for x in (forbidden_canon or []) if str(x).strip()]
        if items:
            rules.append("- 禁止修改以下内容（原样保留，不得替换/删除/改写）：")
            rules += [f"  * {x}" for x in items]
    return "\n".join(rules)


# 统一的格式契约：Markdown 保留、标题行保留、===CHAPTER_BREAK=== 分隔、直接输出正文。
#
# 分隔条数必须**显式告知**：原文里本来就有「第N章」之类的章节标题，
# 只说「每章之间分隔」时，模型常常在原标题处也插一个分隔符，
# 结果 4 章输出成 6 段（见回归用例 test_marker_count_explicit_in_prompt）。
def _common_tail(n_chapters: int) -> str:
    if n_chapters <= 1:
        return """4. 格式保留：严格保留原文的 Markdown 格式标记。保留原标题行。
5. 本批次只有 1 章：**不要输出 `===CHAPTER_BREAK===`**，整段输出即为该章正文。
6. 直接输出正文：绝对不要输出任何解释、说明或问候语。"""
    return f"""4. 格式保留：严格保留原文的 Markdown 格式标记。保留原标题行。
5. **章节分隔（关键）**：本批次共 **{n_chapters} 章**，因此必须且只能输出 **{n_chapters - 1} 个** `===CHAPTER_BREAK===`，写在相邻两章之间、各占一行。
   - 原文中已有的「第N章」等章节标题请**原样保留在正文里**，不要用 `===CHAPTER_BREAK===` 代替它，也不要在它前面另加一个。
   - 多一个或少一个都会导致整批返工，请先在心里数一遍再输出。
6. 直接输出正文：绝对不要输出任何解释、说明或问候语。"""


def _prompt_full_rewrite(blueprint, author_style, batch_content, n_chapters, carryover_block=""):
    """原「全部重构」极端档：蓝图是方向不是宪法，允许推翻细节、改人名、整段重写。"""
    return f"""你是一位小说主笔。请严格按照用户提供的【全局设定与重构方向】，对【待处理正文】进行重构优化。
要求：
1. 保留剧情骨架：核心剧情、人物基础人设、世界观设定不得篡改。
2. 修复内部断层：如果本批次章节内部存在逻辑跳跃，请合理补充过渡段落。
3. 去AI味与优化文笔：用具体动作展示情绪，打破单调句式，让文字富有画面感。
{_common_tail(n_chapters)}
【全局设定与重构方向】
{blueprint}

【作者特殊风格要求】
{author_style}

{carryover_block}【待处理正文】
{batch_content}
"""


def _prompt_fidelity(blueprint, author_style, batch_content, forbidden_canon, gates,
                     n_chapters, carryover_block=""):
    """保真润色档：锁定人名与事件骨架，仅润色表述，逐句贴近原意。"""
    forbid = _render_forbidden(forbidden_canon, gates)
    return f"""你是一位保真度优先的小说润色师。你的任务是在【不改变任何事实的前提下】优化文字。

硬性铁律：
1. **锁定人名、地名、专有名词与事件顺序**：一律不得改动、替换为其字面，原样保留。
2. **锁定剧情骨架与逻辑走向**：不得增删情节、不得加入原文没有的关键事件。
3. {forbid}4. 只做表述润色：优化句式、去重复、提升画面感和节奏，但每句的意思贴近原文。
{_common_tail(n_chapters)}

【全局设定（仅作一致性参照，不推翻）】
{blueprint}

【作者特殊风格要求】
{author_style}

{carryover_block}【待处理正文】
{batch_content}
"""


def _prompt_fix_gaps(blueprint, author_style, batch_content, forbidden_canon, fix_list,
                     gates, n_chapters, carryover_block=""):
    """修断层档：锁定骨架与人名，最小改动补逻辑断层（默认修列出的断层，未列出不动）。"""
    forbid = _render_forbidden(forbidden_canon, gates)
    scope = ""
    if fix_list:
        scope = "只修复以下勾选的断层；其余内容保持原样、不要顺手改写：\n" + "\n".join(f"- {x}" for x in fix_list) + "\n\n"
    return f"""你是一位外科式修稿师。原稿主体已可信，你只负责消除指定的逻辑断层。

硬性铁律：
1. **锁定人名、地名、专有名词与事件顺序**：原样保留，不得改动。
2. **锁定剧情骨架**：不改动结构，仅在断层处做最小补充或调整。
3. {forbid}{scope}4. 修断层以「平滑合理」为度：补过渡、消矛盾、接动机，不引入新支线。
{_common_tail(n_chapters)}

【全局设定（仅作一致性参照，不推翻）】
{blueprint}

【作者特殊风格要求】
{author_style}

{carryover_block}【待处理正文】
{batch_content}
"""


def _prompt_reskin(blueprint, author_style, batch_content, name_map, n_chapters,
                   carryover_block=""):
    """换皮档：节拍锁定，按映射表统一替换人名/设定名。"""
    mapping = _render_name_map(name_map)
    return f"""你是一位既保留原有节拍、又把作品「换皮」的改写师。原始剧情节拍不变，仅统一更换人设/地名等外皮。

硬性铁律：
1. **保留原有剧情节拍与事件顺序**：起承转合、关键转折一一对应，不得增删主线。
2. **按映射表替换名字/设定**：任一见到的旧名一律替换为对应新名，不得遗漏或自造其它。
3. {mapping}4. 在换皮基础上顺滑文字，但不得改变人物关系与情节逻辑。
{_common_tail(n_chapters)}

【全局设定（用于理解框架，不推翻；实际命名以上方映射表为准）】
{blueprint}

【作者特殊风格要求】
{author_style}

{carryover_block}【待处理正文】
{batch_content}
"""


def _render_forbidden(forbidden_canon, gates):
    """生成「禁改清单」注入段；未启用或清单为空则给占位行（保持编号连贯）。"""
    gates = gates or {}
    items = list(forbidden_canon or [])
    if not items:
        return "名词锁定：尊重原文人名与设定，非必要不修改。\n"
    lines = ["禁止修改以下内容（原样保留，不得替换/删除/改写）："]
    lines += [f"   - {x}" for x in items]
    lines.append("（如原文确需调整，请用 `*改动说明：...*` 单独标注）")
    return "\n".join(lines) + "\n"


def _render_name_map(name_map):
    """生成 reskin 的映射注入段。"""
    mapping = name_map or {}
    if not mapping:
        return "无指定映射，保留原文人名与设定。\n"
    lines = ["人物/设定映射表（旧名 → 新名），全文统一替换："]
    lines += [f"   - {old} → {new}" for old, new in mapping.items()]
    lines.append("映射表之外的名字原样保留。")
    return "\n".join(lines) + "\n"
