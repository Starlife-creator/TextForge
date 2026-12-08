"""跨批连续性上下文（自 core/refactor.py 拆出，R2 §3.2 巨型文件
拆分第一步）：上一批结尾片段与前情摘要的裁剪/组装纯函数。

预算口径与 core.budget 的 continuity/story_memo allowance 同源，
片段按 token 裁剪。标记常量在此定义，core.refactor 再导出以
兼容既有 import 路径。
"""
import logging
import re
from pathlib import Path

from utils.tokens import estimate_tokens

logger = logging.getLogger("textforge")

# 跨批连续性上下文的稳定标记（mock/测试据此判断提示词是否带上了上一批结尾）。
# 片段长度按 **token** 裁剪，预算同一来源：core.budget.continuity_token_allowance
CONTINUITY_MARK = "【上一批结尾（仅用于衔接）】"
# 前情摘要：补「事实/人物状态一致」，与结尾片段补「文风衔接」互补。
STORY_MEMO_MARK = "【前情摘要（仅用于保持事实一致）】"
# #5 人物/伏笔档案：项目级持久条目，仅用于称谓/状态/伏笔连续性，不占正文预算外篇幅。
CANON_MARK = "【人物伏笔档案（仅用于一致性参照）】"


def _read_optional(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _shrink(text: str, token_limit: int, *, keep: str) -> str:
    """按 **token** 估算把文本收缩到预算内。keep 决定保留哪一头：

    - `"tail"`：保留结尾（上一批结尾片段 —— 衔接要的是最后几段）
    - `"head"`：保留开头（前情摘要 —— 摘要与人物状态排在前面）
    中文约 1 字 ≈ 1 token，所以第一轮基本就到位；每轮至少前进 1 字，保证收敛。
    """
    cut = text
    while len(cut) > 1 and estimate_tokens(cut) > token_limit:
        over = max(1, estimate_tokens(cut) - token_limit)
        step = min(len(cut) - 1, over)
        cut = cut[step:] if keep == "tail" else cut[: len(cut) - step]
    return cut


def _tail_for_prompt(text: str, token_limit: int) -> str:
    """取结尾片段，按 **token** 裁剪。

    预算（`continuity_token_allowance`）本来就是按 token 留的，两边必须同一口径：
    旧实现按 600 **字符**裁，8000 窗口只预留 320 token，注入的片段能超出预留近一倍，
    最坏把请求顶过模型窗口，白跑一次拆批（一次失败调用在本地模型上就是几分钟）。
    """
    text = (text or "").strip()
    if not text or token_limit <= 2:
        return ""
    if estimate_tokens(text) <= token_limit:
        return text          # 整段都装得下，不加「……」+ 前缀，那是截断过的标记
    tail = _shrink(text, token_limit - 2, keep="tail")   # 给前缀「……」留余量
    if not tail:
        return ""
    # 只在开头这段里找第一个句末标点；若切完剩不下多少内容，就保留完整尾巴。
    for pos in range(min(80, len(tail))):
        if tail[pos] in "。！？\n":
            if len(tail) - pos - 1 >= 40:
                tail = tail[pos + 1:]
            break
    return "……" + tail.strip()


def _continuity_for_batch(output_path, progress, batch, *, token_limit: int) -> str:
    """取当前批次之前最近一章的结尾，用于衔接称谓、语气与未回收伏笔。

    优先读该章的**重构稿**（文风最连续）；并发时同波次前批可能还没写完，
    自动退回该章**原文**，仍为空才继续向前找，避免跳过衔接。
    token_limit 由调用方按 `continuity_token_allowance(req.context_window)` 传入 ——
    必须与请求里预留的那个数是同一个来源。
    """
    chapters = progress.get("chapters") or []
    ids = [str(c.get("id")) for c in chapters]
    try:
        start = ids.index(str(batch["chapter_ids"][0]))
    except (KeyError, ValueError, IndexError):
        return ""
    for i in range(start - 1, -1, -1):
        ch = chapters[i]
        if ch.get("is_empty"):
            continue
        cid = str(ch.get("id"))
        split_file = ch.get("split_file") or f"02_workspace/split/{cid}.txt"
        text = _read_optional(output_path / "02_workspace/reconstructed" / f"chapter_{cid}.txt")
        if not text.strip():
            text = _read_optional(output_path / split_file)
        tail = _tail_for_prompt(text, token_limit)
        if tail:
            return tail
    return ""


_JSON_BLOCK_RE = re.compile(r"```(?:json)?[\s\S]*?```", re.IGNORECASE)


def _compact_story_memo(text: str, token_limit: int) -> str:
    """把上一批诊断压成「剧情 + 人物状态」两段，去掉 JSON 与断层建议。

    断层建议只针对上一批，本批不应再照着改；保留会误导模型重复修已经修过的地方。
    """
    text = (text or "").strip()
    if not text:
        return ""
    text = _JSON_BLOCK_RE.sub("", text).strip()
    text = re.split(r"【结构化诊断", text, maxsplit=1)[0].strip()

    summary = ""
    state = ""
    m = re.search(r"章节摘要[\s\S]*?(?=\n\s*\d[.、]\s*|\n\s*人物状态|$)", text)
    if m:
        summary = m.group(0).strip()
    m = re.search(r"人物状态[\s\S]*?(?=\n\s*\d[.、]\s*|\n\s*断层诊断|$)", text)
    if m:
        state = m.group(0).strip()
    merged = "\n".join(x for x in (summary, state) if x) or text
    merged = re.sub(r"\n{3,}", "\n\n", merged).strip()
    # 裁剪口径与 continuity 一致：按 token 估算收，而不是按字符数硬切
    # （调用方传进来的就是 story_memo_token_allowance 的预留值）。摘要在前，保留**开头**。
    if estimate_tokens(merged) <= token_limit:
        return merged
    return _shrink(merged, max(1, token_limit - 1), keep="head").rstrip() + "……"


def _story_memo_for_batch(output_path, progress, batch, token_limit: int = 500) -> str:
    """取最近一个与当前批次无章节重叠的已诊断批次的摘要。"""
    batches = progress.get("batches") or []
    current = {str(c) for c in (batch.get("chapter_ids") or [])}
    if not current or not batches:
        return ""
    idx = next(
        (i for i, b in enumerate(batches) if b.get("batch_id") == batch.get("batch_id")),
        None,
    )
    if idx is None:
        # 单章重生成只传 chapter_ids，没有 batch_id：按章节归属定位
        idx = next(
            (i for i, b in enumerate(batches)
             if current & {str(c) for c in (b.get("chapter_ids") or [])}),
            None,
        )
    if idx is None:
        return ""
    output_path = Path(output_path)
    for prev in reversed(batches[:idx]):
        if current & {str(c) for c in (prev.get("chapter_ids") or [])}:
            continue
        sid = prev.get("batch_id")
        if sid is None:
            continue
        try:
            text = _read_optional(output_path / f"01_summaries/batch_{int(sid):02d}.txt")
        except (TypeError, ValueError):
            continue
        memo = _compact_story_memo(text, token_limit)
        if memo:
            return memo
    return ""
