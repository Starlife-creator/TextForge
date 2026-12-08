"""#5 人物 / 伏笔档案：项目级持久化 + 按预算注入命中条目 + LLM 自动抽取。

现状：跨批次一致性只靠「上一章结尾」和短 memo，人物称谓、伏笔状态没有累积档案，
长书跑到几十批后称谓漂移、伏笔忘回收只能靠人工抽读。

本模块的闭环：
- 人物表：姓名 / 别名 / 身份 / 状态 / 出场章；
- 伏笔表：描述 / 埋设章 / 回收章 / 状态；
- 持久化到 `02_workspace/canon/canon.json` 与 `canon.md`；
- 重构提示词按结构化台账摘要注入（关键词命中优先，未回收伏笔按埋设
  先后排序并标注已埋设章数，常驻条目补预算，未命中不占预算）；
- 每波重构后由 LLM 自动抽取新人物 / 新伏笔 / 人物状态变化 / 伏笔回收
  （`extract_canon_updates` + `apply_canon_extract`），伏笔状态机由此
  从「未回收」推进到「已回收」；抽取失败不影响批次交付。

**未落地范围（🟡）**：人物关系网与地点/物品档案（仍不在本期范围）。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from utils.atomic import atomic_write_json

logger = logging.getLogger("textforge")

CANON_DIR = Path("02_workspace") / "canon"
CANON_JSON = "canon.json"
CANON_MD = "canon.md"

#: 注入提示词的档案字符预算（中文约 1 字 ≈ 1 token；占 context_window 的小份额）。
CANON_BUDGET_CHARS = 1200

PERSON_FIELDS = ("name", "aliases", "identity", "status", "chapters")
FORESHADOW_FIELDS = ("id", "description", "planted_chapter", "resolved_chapter", "status")


def empty_canon() -> dict:
    return {"version": 1, "persons": [], "foreshadows": []}


def _canon_dir(output_path: Path) -> Path:
    return Path(output_path) / CANON_DIR


def _canon_json_path(output_path: Path) -> Path:
    return _canon_dir(output_path) / CANON_JSON


def load_canon(output_path: Path) -> dict:
    """读取档案；文件缺失 / 损坏 / 结构不符时返回空骨架，不抛到流水线主循环。

    手改过的 canon.json 可能缺 chapters 键或含缺 name 的脏条目：这里就地清洗，
    让后续 `person["name"]` / `person["chapters"]` 不会 KeyError，也不把脏数据
    静默带进批次提示词。
    """
    path = _canon_json_path(output_path)
    if not path.exists():
        return empty_canon()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_canon()
    if not isinstance(data, dict) or not isinstance(data.get("persons"), list):
        return empty_canon()
    cleaned_persons: list[dict] = []
    for p in data["persons"]:
        if not isinstance(p, dict) or not str(p.get("name") or "").strip():
            continue  # 缺 name 的脏条目直接丢弃，不进后续索引
        p.setdefault("aliases", [])
        p.setdefault("identity", "")
        p.setdefault("status", "")
        p.setdefault("chapters", [])
        cleaned_persons.append(p)
    data["persons"] = cleaned_persons
    if not isinstance(data.get("foreshadows"), list):
        data["foreshadows"] = []
    data.setdefault("version", 1)
    return data


def save_canon(output_path: Path, canon: dict) -> Path:
    """原子写 canon.json，并同步生成人读版 canon.md。"""
    path = _canon_json_path(output_path)
    atomic_write_json(path, canon)
    (path.parent / CANON_MD).write_text(render_markdown(canon), encoding="utf-8")
    return path


def _dedupe(items: list) -> list:
    out: list = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def upsert_person(canon: dict, *, name: str, aliases: tuple | list = (),
                  identity: str = "", status: str = "", chapter: str | None = None) -> dict:
    """登记或更新人物；按姓名/别名去重，新出场章追加进 chapters 列表。"""
    name = str(name).strip()
    if not name:
        raise ValueError("人物姓名不能为空")
    entry: dict | None = None
    for person in canon["persons"]:
        if person["name"] == name or name in person.get("aliases", []):
            entry = person
            break
    if entry is None:
        entry = {"name": name, "aliases": [], "identity": identity,
                 "status": status, "chapters": []}
        canon["persons"].append(entry)
    entry["aliases"] = _dedupe(entry.get("aliases", []) + list(aliases))
    if identity:
        entry["identity"] = identity
    if status:
        entry["status"] = status
    if chapter and str(chapter) not in entry["chapters"]:
        entry["chapters"].append(str(chapter))
    return entry


def upsert_foreshadow(canon: dict, *, description: str, chapter: str | None = None,
                      status: str = "open", planted_chapter: str | None = None,
                      resolved_chapter: str | None = None) -> dict:
    """登记伏笔；同描述未回收条目复用，否则追加新条目。"""
    description = str(description).strip()
    if not description:
        raise ValueError("伏笔描述不能为空")
    entry: dict | None = None
    for f in canon["foreshadows"]:
        if f["description"] == description and f["status"] != "resolved":
            entry = f
            break
    if entry is None:
        entry = {
            "id": f"f{len(canon['foreshadows']) + 1}",
            "description": description,
            "planted_chapter": planted_chapter or chapter,
            "resolved_chapter": None,
            "status": status,
        }
        canon["foreshadows"].append(entry)
    if status:
        entry["status"] = status
    if resolved_chapter:
        entry["resolved_chapter"] = str(resolved_chapter)
        entry["status"] = "resolved"
    elif planted_chapter:
        entry["planted_chapter"] = str(planted_chapter)
    return entry


def apply_batch(canon: dict, chapter_id: str, text: str) -> None:
    """批次落盘后的增量更新：已知人物在本章出现就补记出场章。"""
    text = text or ""
    for person in canon["persons"]:
        candidates = [person["name"], *person.get("aliases", [])]
        if any(name and name in text for name in candidates):
            if str(chapter_id) not in person["chapters"]:
                person["chapters"].append(str(chapter_id))


# ---------------------------------------------------------------------------
# P1-1 canon 自动化一期：LLM 自动抽取 + 伏笔状态推进
# ---------------------------------------------------------------------------

#: 抽取提示词里正文的总字符上限（按章均分截断），控制每波一次调用的成本。
EXTRACT_TEXT_BUDGET_CHARS = 12000
_EXTRACT_MAX_TOKENS = 1200

_EXTRACT_PROMPT = """你是小说设定档案员。根据下面给出的本批章节正文与现有档案，
抽取本批发生的档案变化，只输出一个 JSON 对象，不要输出任何解释文字。

输出格式（没有的字段给空数组）：
{"new_persons":[{"name":"姓名","aliases":["别名"],"identity":"身份","status":"当前状态"}],
 "person_updates":[{"name":"已有人物姓名","status":"新状态"}],
 "new_foreshadows":[{"description":"伏笔描述（一句话）"}],
 "resolved_foreshadows":[{"description":"与现有未回收伏笔相同或近似的描述"}]}

规则：
- 只记录正文里确实出现/发生的内容，不要推测、不要剧透后文；
- new_persons 只列现有档案里没有的人物；已有人物的新状态走 person_updates；
- resolved_foreshadows 只列在本批正文里被明确回收/揭晓的既有伏笔。

现有档案人物：{persons}
现有未回收伏笔：{foreshadows}

本批正文：
{text}
"""


def _clean_str(v: object, limit: int) -> str:
    return str(v or "").strip()[:limit]


def parse_canon_extract(text: str) -> dict | None:
    """从 LLM 输出里解析抽取 JSON；解析不出或结构不对返回 None。

    容忍 ```json 围栏与前后杂字：取第一个 { 到最后一个 } 之间内容。
    每类条目做字段清洗与数量/长度封顶，脏条目丢弃而不是整包失败。
    """
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    def _persons(key: str, with_status: bool) -> list[dict]:
        out = []
        for item in (data.get(key) or [])[:20]:
            if not isinstance(item, dict):
                continue
            name = _clean_str(item.get("name"), 40)
            if not name:
                continue
            entry: dict = {"name": name}
            if with_status:
                entry["aliases"] = [_clean_str(a, 40) for a in (item.get("aliases") or [])[:5]
                                    if _clean_str(a, 40)]
                entry["identity"] = _clean_str(item.get("identity"), 120)
            entry["status"] = _clean_str(item.get("status"), 120)
            out.append(entry)
        return out

    def _foreshadows(key: str) -> list[dict]:
        out = []
        for item in (data.get(key) or [])[:20]:
            if not isinstance(item, dict):
                continue
            desc = _clean_str(item.get("description"), 200)
            if desc:
                out.append({"description": desc})
        return out

    return {
        "new_persons": _persons("new_persons", True),
        "person_updates": _persons("person_updates", False),
        "new_foreshadows": _foreshadows("new_foreshadows"),
        "resolved_foreshadows": _foreshadows("resolved_foreshadows"),
    }


def apply_canon_extract(canon: dict, extract: dict, chapter_id: str) -> dict:
    """把抽取结果并入档案，返回本次变更统计。

    伏笔回收按描述匹配：与未回收条目描述互为子串即视为同一伏笔，
    置 status=resolved 并记回收章——状态机由此推进。
    """
    stats = {"new_persons": 0, "person_updates": 0,
             "new_foreshadows": 0, "resolved_foreshadows": 0}
    if not extract:
        return stats
    known_names = {p["name"] for p in canon["persons"]}
    for item in extract.get("new_persons") or []:
        if item["name"] in known_names:
            continue
        upsert_person(canon, name=item["name"], aliases=item.get("aliases") or [],
                      identity=item.get("identity", ""), status=item.get("status", ""),
                      chapter=str(chapter_id))
        known_names.add(item["name"])
        stats["new_persons"] += 1
    for item in extract.get("person_updates") or []:
        for person in canon["persons"]:
            if person["name"] == item["name"] or item["name"] in person.get("aliases", []):
                if item.get("status"):
                    person["status"] = item["status"]
                    stats["person_updates"] += 1
                break
    for item in extract.get("new_foreshadows") or []:
        before = len(canon["foreshadows"])
        upsert_foreshadow(canon, description=item["description"],
                          planted_chapter=str(chapter_id))
        if len(canon["foreshadows"]) > before:
            stats["new_foreshadows"] += 1
    for item in extract.get("resolved_foreshadows") or []:
        desc = item["description"]
        for f in canon["foreshadows"]:
            if f.get("status") == "resolved":
                continue
            if desc in f["description"] or f["description"] in desc:
                f["status"] = "resolved"
                f["resolved_chapter"] = str(chapter_id)
                stats["resolved_foreshadows"] += 1
                break
    return stats


async def extract_canon_updates(req: object, chapter_texts: dict, canon: dict, *,
                                run_id: str | None = None,
                                emit: object = None) -> dict | None:
    """调用 LLM 抽取本批章节的档案变化；任何失败返回 None（不抛）。

    chapter_texts 为 {chapter_id: text}；正文按总预算截断后进提示词。
    调用方式与 chapter_ai.llm_detect_starts 同款（pick_endpoint +
    make_httpx_client + call_with_retry），端点取 refactor 阶段。
    """
    from core.api_client import pick_endpoint, make_httpx_client, call_with_retry
    if not chapter_texts:
        return None
    per = max(500, EXTRACT_TEXT_BUDGET_CHARS // max(1, len(chapter_texts)))
    body_parts = []
    for cid, text in chapter_texts.items():
        body_parts.append(f"--- 第{cid}章 ---\n{(text or '')[:per]}")
    persons = "、".join(p["name"] for p in canon.get("persons") or []) or "（无）"
    open_f = [f["description"] for f in canon.get("foreshadows") or []
              if f.get("status") != "resolved"]
    # 注意：提示词含 JSON 示例花括号，不能用 str.format，逐项 replace
    prompt = (_EXTRACT_PROMPT
              .replace("{persons}", persons)
              .replace("{foreshadows}", "；".join(open_f) or "（无）")
              .replace("{text}", "\n\n".join(body_parts)))
    ep = pick_endpoint(req, "refactor")
    payload = {"model": ep["model"],
               "messages": [{"role": "user", "content": prompt}],
               "temperature": 0.1, "max_tokens": _EXTRACT_MAX_TOKENS,
               "stream": True}
    try:
        async with make_httpx_client(req, api_url=ep.get("api_url"),
                                     api_key=ep["api_key"]) as client:
            text, _usage, _attempt = await call_with_retry(
                client, ep["api_url"], payload, emit, run_id)
    except Exception as e:
        logger.warning(f"[canon] LLM 抽取调用失败（忽略）: {str(e)[:160]}")
        return None
    extract = parse_canon_extract(text)
    if extract is None:
        logger.warning(f"[canon] LLM 抽取输出无法解析（忽略）: {str(text)[:160]}")
    return extract


def _person_line(p: dict) -> str:
    aliases = "、".join(p.get("aliases") or [])
    alias_part = f"（别名：{aliases}）" if aliases else ""
    identity = p.get("identity") or "身份待补"
    status = p.get("status") or "状态未明"
    chapters = "、".join(str(c) for c in p.get("chapters") or []) or "—"
    return f"- **{p['name']}**{alias_part}：身份={identity}；状态={status}；出场章={chapters}"


def _chapter_num(raw: object) -> int | None:
    m = re.match(r"\s*(\d+)", str(raw or ""))
    return int(m.group(1)) if m else None


def _foreshadow_line(f: dict, current_chapter: int | None = None) -> str:
    state = "已回收" if f.get("status") == "resolved" else "未回收"
    planted = f.get("planted_chapter") or "—"
    resolved = f.get("resolved_chapter") or "—"
    age = ""
    if f.get("status") != "resolved" and current_chapter is not None:
        p = _chapter_num(planted)
        if p is not None and current_chapter > p:
            age = f"；已埋设{current_chapter - p}章未回收"
    return f"- [{state}] {f['description']}（埋设章={planted}；回收章={resolved}{age}）"


def render_markdown(canon: dict) -> str:
    lines = ["# 人物 / 伏笔档案（自动维护，供一致性参照）", ""]
    lines.append("## 人物表")
    if canon["persons"]:
        lines.extend(_person_line(p) for p in canon["persons"])
    else:
        lines.append("- （暂无人物记录）")
    lines.append("")
    lines.append("## 伏笔表")
    if canon["foreshadows"]:
        lines.extend(_foreshadow_line(f) for f in canon["foreshadows"])
    else:
        lines.append("- （暂无伏笔记录）")
    return "\n".join(lines) + "\n"


def build_canon_context(canon: dict, *, keywords: tuple[str, ...] = (),
                        budget_chars: int = CANON_BUDGET_CHARS,
                        current_chapter: int | None = None) -> str:
    """按预算注入结构化台账摘要：关键词命中优先；伏笔在命中之后按
    「未回收且埋设最早」排序（长线伏笔最容易断，优先占预算），已回收
    垫底；current_chapter 给出时未回收伏笔标注已埋设章数。

    返回空字符串表示本轮无档案可注入（空档案 / 全部未命中且预算内无常驻条目）。
    """
    persons = canon.get("persons") or []
    foreshadows = canon.get("foreshadows") or []
    keywords = tuple(k for k in keywords if str(k).strip())

    def _hit(*candidates: str) -> bool:
        return any(k and c and k in c for c in candidates for k in keywords)

    p_hit = [p for p in persons if _hit(p["name"], *p.get("aliases", []))]
    p_rest = [p for p in persons if p not in p_hit]
    f_hit = [f for f in foreshadows if _hit(f["description"])]
    f_rest = [f for f in foreshadows if f not in f_hit]

    def _f_order(f: dict) -> tuple:
        resolved_rank = 1 if f.get("status") == "resolved" else 0
        planted = _chapter_num(f.get("planted_chapter"))
        return (resolved_rank, planted if planted is not None else 1 << 30)

    f_rest.sort(key=_f_order)

    block: list[str] = []
    used = 0

    def _add(line: str) -> bool:
        nonlocal used
        if used + len(line) > budget_chars:
            return False
        block.append(line)
        used += len(line)
        return True

    if persons:
        _add("【人物档案（仅用于保持称谓与状态一致，不要复述进正文）】")
        for p in p_hit + p_rest:
            _add(_person_line(p))
    if foreshadows:
        _add("【伏笔档案（保持埋设与回收的连续性，不要剧透回收安排）】")
        for f in f_hit + f_rest:
            _add(_foreshadow_line(f, current_chapter))
    return "\n".join(block)
