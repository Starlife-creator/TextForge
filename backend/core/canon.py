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

**关系与台账（R2 §3.1 最小形态）**：人物条目带 relations（对方→
{type, chapter, history}），抽取走 relation_updates 独立通道，不再
挤进 status 被覆盖；地点/物品合为 assets 台账（name/holder/status/
chapter），随剩余预算注入。不追求图结构遍历。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from utils.atomic import atomic_write_json

logger = logging.getLogger("textforge")

CANON_DIR = Path("02_workspace") / "canon"
CANON_JSON = "canon.json"
CANON_MD = "canon.md"

#: 注入提示词的档案字符预算（中文约 1 字 ≈ 1 token；占 context_window 的小份额）。
CANON_BUDGET_CHARS = 1200



def empty_canon() -> dict:
    return {"version": 1, "persons": [], "foreshadows": [], "assets": []}


def upsert_asset(canon: dict, *, name: str, holder: str = "",
                 status: str = "", chapter: str | None = None) -> tuple[dict, bool]:
    """登记或更新地点/物品台账条目（R2 §3.1 最小形态，按名去重）。

    返回 (条目, 是否实际变更)。R3 P1-07：旧实现不区分新建/更新，
    调用方按「条数增加」计数，既有资产的持有者变更不计 stats，
    调用方据此误判「无变更」跳过 save_canon，变更静默丢失。
    """
    name = str(name).strip()
    if not name:
        raise ValueError("台账条目名不能为空")
    entry = next((a for a in canon.setdefault("assets", [])
                  if a.get("name") == name), None)
    if entry is None:
        entry = {"name": name, "holder": holder, "status": status,
                 "chapter": str(chapter) if chapter is not None else ""}
        canon["assets"].append(entry)
        return entry, True
    changed = False
    if holder and entry.get("holder") != holder:
        entry["holder"] = holder
        changed = True
    if status and entry.get("status") != status:
        entry["status"] = status
        changed = True
    if chapter is not None and entry.get("chapter") != str(chapter):
        entry["chapter"] = str(chapter)
        changed = True
    return entry, changed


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
        p.setdefault("status_history", [])
        p.setdefault("relations", {})
        p.setdefault("chapters", [])
        # R2-11 旧档迁移：由完整 chapters 列表回填首/最近/次数后瘦身
        if "appearances" not in p:
            p["appearances"] = len(p["chapters"])
            p["first_chapter"] = p["chapters"][0] if p["chapters"] else ""
            p["last_chapter"] = p["chapters"][-1] if p["chapters"] else ""
            p["chapters"] = p["chapters"][-3:]
        cleaned_persons.append(p)
    data["persons"] = cleaned_persons
    # R3 P1-05：next_fid 无条件与存量最大编号对齐。旧实现只在键缺失时
    # 回填，存量陈旧值（手改/旧版 bug/合并冲突产物）会被原样保留，新伏笔
    # 编号随即与存量碰撞；非数字的存量值按 0 处理，走同一 max 逻辑。
    _fid_nums = [int(str(f.get("id") or "")[1:])
                 for f in data.get("foreshadows") or []
                 if isinstance(f, dict) and str(f.get("id") or "")[1:].isdigit()]
    try:
        _stored_fid = int(data.get("next_fid") or 0)
    except (TypeError, ValueError):
        _stored_fid = 0
    data["next_fid"] = max(_stored_fid, max(_fid_nums) if _fid_nums else 0)
    # R3 P1-08：foreshadows/assets 与 persons 做对等清洗。旧实现只清洗
    # persons，伏笔缺 description、资产缺 name 的脏条目会直达注入/渲染
    # 路径抛 KeyError，且注入路径无兜底，可打断整轮重构——与本函数
    # 「不抛到流水线主循环」的承诺相悖。
    if not isinstance(data.get("foreshadows"), list):
        data["foreshadows"] = []
    cleaned_foreshadows: list[dict] = []
    for f in data["foreshadows"]:
        if not isinstance(f, dict) or not str(f.get("description") or "").strip():
            logger.warning("[canon] 丢弃脏伏笔条目（非对象或缺 description）")
            continue
        f.setdefault("id", "")
        f.setdefault("status", "open")
        f.setdefault("planted_chapter", None)
        f.setdefault("resolved_chapter", None)
        f.setdefault("resolved_chapters", [])
        cleaned_foreshadows.append(f)
    data["foreshadows"] = cleaned_foreshadows
    if not isinstance(data.get("assets"), list):
        data["assets"] = []
    cleaned_assets: list[dict] = []
    for a in data["assets"]:
        if not isinstance(a, dict) or not str(a.get("name") or "").strip():
            logger.warning("[canon] 丢弃脏台账条目（非对象或缺 name）")
            continue
        a.setdefault("holder", "")
        a.setdefault("status", "")
        a.setdefault("chapter", "")
        cleaned_assets.append(a)
    data["assets"] = cleaned_assets
    # R3 P1-01：load 时回放待确认队列（人物可能已被手改/后续波次登记）
    _replay_pending(data)
    data.setdefault("version", 1)
    return data


#: 主档案保留的最近已回收伏笔条数，其余归档（R2-11）。
ARCHIVE_RESOLVED_KEEP = 10
CANON_ARCHIVE_JSON = "canon_archive.json"


def _archive_overflow(output_path: Path, canon: dict) -> None:
    """把超出保留数的已回收伏笔移入 canon_archive.json（R2-11）。

    归档文件只追加不回读进注入路径；失败只记日志，不阻断保存。
    """
    resolved = [f for f in canon.get("foreshadows") or []
                if f.get("status") == "resolved"]
    if len(resolved) <= ARCHIVE_RESOLVED_KEEP:
        return
    resolved.sort(key=lambda f: _chapter_num(f.get("resolved_chapter")) or -1)
    overflow = resolved[:len(resolved) - ARCHIVE_RESOLVED_KEEP]
    # R3 P1-04：先成功写归档、再从主档移除溢出条目。旧实现先删后写，
    # 归档写失败（磁盘满/权限/文件被占）即永久丢失溢出的已回收伏笔；
    # 且归档文件损坏时以空表兜底续写，会静默销毁此前全部归档。
    apath = _canon_dir(output_path) / CANON_ARCHIVE_JSON
    archive: dict = {"foreshadows": []}
    if apath.exists():
        try:
            loaded = json.loads(apath.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) \
                    or not isinstance(loaded.get("foreshadows"), list):
                raise ValueError("归档结构不符")
            archive = loaded
        except (OSError, json.JSONDecodeError, ValueError):
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            try:
                apath.rename(apath.with_name(f"{apath.name}.corrupt-{stamp}"))
                logger.warning(f"[canon] 归档文件损坏，已改名备份: {apath.name}.corrupt-{stamp}")
            except OSError:
                logger.warning("[canon] 归档文件损坏且改名备份失败，保留溢出条目于主档")
                return
    seen = {f.get("id") for f in archive.get("foreshadows") or []}
    archive.setdefault("foreshadows", []).extend(
        f for f in overflow if f.get("id") not in seen)
    try:
        atomic_write_json(apath, archive)
    except Exception as e:
        logger.warning(f"[canon] 伏笔归档写入失败，溢出条目保留在主档: {e}")
        return
    canon["foreshadows"] = [f for f in canon["foreshadows"] if f not in overflow]


def save_canon(output_path: Path, canon: dict) -> Path:
    """原子写 canon.json，并同步生成人读版 canon.md。"""
    _archive_overflow(output_path, canon)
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
                 "status": "", "status_history": [], "chapters": []}
        canon["persons"].append(entry)
    entry["aliases"] = _dedupe(entry.get("aliases", []) + list(aliases))
    if identity:
        entry["identity"] = identity
    if status:
        _set_status(entry, status, chapter)
    if chapter:
        _note_appearance(entry, chapter)
    return entry


def _note_appearance(entry: dict, chapter: object) -> None:
    """记录一次出场（R2-11 瘦身）：只维护首章/最近章/次数，chapters
    列表仅保留最近 3 章作兼容展示，不再随出场次数无界增长。"""
    chapter = str(chapter)
    if entry.get("last_chapter") == chapter:
        return
    if not entry.get("first_chapter"):
        entry["first_chapter"] = chapter
    entry["last_chapter"] = chapter
    entry["appearances"] = int(entry.get("appearances") or 0) + 1
    chapters = entry.setdefault("chapters", [])
    if chapter not in chapters:
        chapters.append(chapter)
        del chapters[:-3]


#: status 历史保留条数（R2-03：整串覆盖改追加式，旧状态不再被无声销毁）。
STATUS_HISTORY_LIMIT = 5


def _set_status(entry: dict, status: str, chapter: str | None) -> None:
    """追加式更新人物状态：当前值取最新，历史保留最近 N 条待查。

    同值重复申报不重复入史；chapter 可为 None（手工登记路径）。
    """
    status = str(status or "").strip()
    if not status:
        return
    if entry.get("status") == status:
        return
    entry["status"] = status
    history = entry.setdefault("status_history", [])
    history.append({"chapter": str(chapter) if chapter is not None else "",
                    "status": status})
    del history[:-STATUS_HISTORY_LIMIT]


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
    reused = entry is not None
    if entry is None:
        # 编号用持久计数器，避免归档移除条目后 len 缩小造成 ID 碰撞（R2-11）
        nxt = int(canon.get("next_fid") or 0) + 1
        canon["next_fid"] = nxt
        entry = {
            "id": f"f{nxt}",
            "description": description,
            "planted_chapter": planted_chapter or chapter,
            "resolved_chapter": None,
            "resolved_chapters": [],
            "status": status,
        }
        canon["foreshadows"].append(entry)
    if status:
        # R3 P1-13：复用既有条目时状态只许单向推进（open→partial→
        # resolved），默认参数 open 不得把 partial 打回 open 造成
        # 「open 但有回收章」的自相矛盾状态。
        order = {"open": 0, "partial": 1, "resolved": 2}
        if not reused or order.get(status, 0) >= order.get(entry["status"], 0):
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
            _note_appearance(person, chapter_id)


# ---------------------------------------------------------------------------
# P1-1 canon 自动化一期：LLM 自动抽取 + 伏笔状态推进
# ---------------------------------------------------------------------------

#: 抽取提示词里正文的总字符上限（按章均分截断），控制每波一次调用的成本。
EXTRACT_TEXT_BUDGET_CHARS = 12000
#: 抽取提示词里档案段（人物名 + 未回收伏笔）的字符上限（R2-11 封顶）。
EXTRACT_ARCHIVE_BUDGET_CHARS = 3000
_EXTRACT_MAX_TOKENS = 1200

_EXTRACT_PROMPT = """你是小说设定档案员。根据下面给出的本批章节正文与现有档案，
抽取本批发生的档案变化，只输出一个 JSON 对象，不要输出任何解释文字。

输出格式（没有的字段给空数组）：
{"new_persons":[{"name":"姓名","aliases":["别名"],"identity":"身份","status":"当前状态"}],
 "person_updates":[{"name":"已有人物姓名","identity":"新身份（无变化可省略）","status":"新状态"}],
 "new_foreshadows":[{"description":"伏笔描述（一句话）"}],
 "resolved_foreshadows":[{"id":"伏笔编号（如 f3）","partial":false}],
 "relation_updates":[{"name":"人物姓名","target":"对方姓名","type":"当前关系（如 结盟/反目/师徒）"}],
 "new_assets":[{"name":"重要地点或物品名","holder":"持有者或所在（人物名/地点）","status":"当前状态"}],
 "asset_updates":[{"name":"已有地点或物品名","holder":"新持有者（无变化可省略）","status":"新状态"}]}

规则：
- 只记录正文里确实出现/发生的内容，不要推测、不要剧透后文；
- new_persons 只列现有档案里没有的人物；已有人物的新状态走 person_updates；
- 人物之间关系发生变化（结盟、反目、决裂、和解等）走 relation_updates，
  不要把关系挤进 status；
- resolved_foreshadows 只列在本批正文里被明确回收/揭晓的既有伏笔，
  必须回报下方清单里的编号 id；一条伏笔只揭晓了一部分时标 "partial":true；
  实在对应不上编号时才给 {"description":"与既有伏笔相同或近似的描述"}。

现有档案人物：{persons}
现有未回收伏笔（编号：描述）：{foreshadows}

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

    def _persons(key: str, with_aliases: bool) -> list[dict]:
        raw = data.get(key) or []
        if len(raw) > 20:
            logger.warning(f"[canon] 抽取结果 {key} 共 {len(raw)} 条，超出每类上限 20，尾部已截断")
        out = []
        for item in raw[:20]:
            if not isinstance(item, dict):
                continue
            name = _clean_str(item.get("name"), 40)
            if not name:
                continue
            entry: dict = {"name": name}
            if with_aliases:
                entry["aliases"] = [_clean_str(a, 40) for a in (item.get("aliases") or [])[:5]
                                    if _clean_str(a, 40)]
            # R2-03：person_updates 也取 identity（原白名单丢弃，身份揭晓被冻结）
            entry["identity"] = _clean_str(item.get("identity"), 120)
            if len(str(item.get("status") or "")) > 120:
                logger.warning(f"[canon] 抽取结果 {key} 中 {name} 的 status 超 120 字，已截断")
            entry["status"] = _clean_str(item.get("status"), 120)
            out.append(entry)
        return out

    def _foreshadows(key: str) -> list[dict]:
        raw = data.get(key) or []
        if len(raw) > 20:
            logger.warning(f"[canon] 抽取结果 {key} 共 {len(raw)} 条，超出每类上限 20，尾部已截断")
        out = []
        for item in raw[:20]:
            if not isinstance(item, dict):
                continue
            if len(str(item.get("description") or "")) > 200:
                logger.warning(f"[canon] 抽取结果 {key} 中一条 description 超 200 字，已截断")
            desc = _clean_str(item.get("description"), 200)
            entry: dict = {"description": desc}
            fid = _clean_str(item.get("id"), 12)
            if fid:
                entry["id"] = fid
            if item.get("partial"):
                entry["partial"] = True
            if desc or fid:
                out.append(entry)
        return out

    def _relations(key: str) -> list[dict]:
        out = []
        for item in (data.get(key) or [])[:20]:
            if not isinstance(item, dict):
                continue
            name = _clean_str(item.get("name"), 40)
            target = _clean_str(item.get("target"), 40)
            rtype = _clean_str(item.get("type"), 40)
            if name and target and rtype:
                out.append({"name": name, "target": target, "type": rtype})
        return out

    def _assets(key: str) -> list[dict]:
        out = []
        for item in (data.get(key) or [])[:20]:
            if not isinstance(item, dict):
                continue
            name = _clean_str(item.get("name"), 60)
            if name:
                out.append({"name": name,
                            "holder": _clean_str(item.get("holder"), 60),
                            "status": _clean_str(item.get("status"), 120)})
        return out

    return {
        "new_persons": _persons("new_persons", True),
        "person_updates": _persons("person_updates", False),
        "new_foreshadows": _foreshadows("new_foreshadows"),
        "resolved_foreshadows": _foreshadows("resolved_foreshadows"),
        "relation_updates": _relations("relation_updates"),
        "new_assets": _assets("new_assets"),
        "asset_updates": _assets("asset_updates"),
    }


def apply_canon_extract(canon: dict, extract: dict, chapter_id: str) -> dict:
    """把抽取结果并入档案，返回本次变更统计。

    伏笔回收按描述匹配：与未回收条目描述互为子串即视为同一伏笔，
    置 status=resolved 并记回收章——状态机由此推进。
    """
    stats = {"new_persons": 0, "person_updates": 0,
             "new_foreshadows": 0, "resolved_foreshadows": 0, "pending_updates": 0,
             "relation_updates": 0, "assets": 0, "skipped_foreshadows": 0}
    if not extract:
        return stats

    def _index() -> dict:
        """姓名 ∪ 别名 → 人物条目（R2-03：已知判定全仓统一口径）。"""
        idx: dict = {}
        for p in canon["persons"]:
            idx.setdefault(p["name"], p)
            for a in p.get("aliases") or []:
                idx.setdefault(a, p)
        return idx

    index = _index()
    for item in extract.get("new_persons") or []:
        known = index.get(item["name"]) or next(
            (index[a] for a in item.get("aliases") or [] if a in index), None)
        if known is not None:
            # 已知人物误报为新人（C2-10）：只并别名、补空缺字段，不回滚已有状态
            known["aliases"] = _dedupe(
                known.get("aliases", []) + list(item.get("aliases") or []) + [item["name"]])
            if not known.get("identity") and item.get("identity"):
                known["identity"] = item["identity"]
            if not known.get("status") and item.get("status"):
                _set_status(known, item["status"], str(chapter_id))
            stats["person_updates"] += 1
            continue
        upsert_person(canon, name=item["name"], aliases=item.get("aliases") or [],
                      identity=item.get("identity", ""), status=item.get("status", ""),
                      chapter=str(chapter_id))
        index = _index()
        stats["new_persons"] += 1
    # R3 P1-01：新人物登记后回放待确认队列（此前排队的未命中更新）
    if _replay_pending(canon):
        index = _index()
    for item in extract.get("person_updates") or []:
        person = index.get(item["name"])
        if person is None:
            # 未登记称谓的更新不再静默丢弃：进待确认队列并记日志（C2-10）
            canon.setdefault("pending_updates", []).append(
                {"name": item["name"], "identity": item.get("identity", ""),
                 "status": item.get("status", ""), "chapter": str(chapter_id)})
            stats["pending_updates"] += 1
            logger.warning(f"[canon] 人物更新未命中已知人物，转待确认队列: {item['name']}")
            continue
        changed = False
        if item.get("identity"):
            # R2-03：identity 放开更新，身份揭晓不再被永久冻结（C2-9）
            person["identity"] = item["identity"]
            changed = True
        if item.get("status"):
            _set_status(person, item["status"], str(chapter_id))
            changed = True
        if changed:
            stats["person_updates"] += 1
    for item in extract.get("new_foreshadows") or []:
        desc = item["description"]
        dup = next((f for f in canon["foreshadows"]
                    if f.get("status") != "resolved"
                    and _is_duplicate_foreshadow(desc, f["description"])), None)
        if dup is not None:
            # 同义伏笔重复登记拦截（C2-7）：与既有未回收条目高度重叠时
            # 不新建。R3 P1-06：跳过升为 warning 并计入 stats，波次日志
            # 可见，避免误杀无声无息。
            stats["skipped_foreshadows"] += 1
            logger.warning(f"[canon] 新伏笔与既有条目 {dup.get('id')} 高度重叠，跳过登记: {desc[:40]}")
            continue
        before = len(canon["foreshadows"])
        upsert_foreshadow(canon, description=desc,
                          planted_chapter=str(chapter_id))
        if len(canon["foreshadows"]) > before:
            stats["new_foreshadows"] += 1
    for item in extract.get("resolved_foreshadows") or []:
        if _advance_foreshadow(canon, item, str(chapter_id)):
            stats["resolved_foreshadows"] += 1
    index = _index()
    for item in extract.get("relation_updates") or []:
        person = index.get(item["name"])
        if person is None:
            canon.setdefault("pending_updates", []).append(
                {"kind": "relation", **item, "chapter": str(chapter_id)})
            stats["pending_updates"] += 1
            logger.warning(f"[canon] 关系更新未命中已知人物，转待确认队列: {item['name']}")
            continue
        _apply_relation(person, item["target"], item["type"], str(chapter_id))
        stats["relation_updates"] += 1
    for item in extract.get("new_assets") or []:
        # R3 P1-07：按实际变更计数（新建或字段变化），两条路径口径统一
        _entry, changed = upsert_asset(
            canon, name=item["name"], holder=item.get("holder", ""),
            status=item.get("status", ""), chapter=str(chapter_id))
        if changed:
            stats["assets"] += 1
    for item in extract.get("asset_updates") or []:
        if any(a.get("name") == item["name"] for a in canon.get("assets") or []):
            _entry, changed = upsert_asset(
                canon, name=item["name"], holder=item.get("holder", ""),
                status=item.get("status", ""), chapter=str(chapter_id))
            if changed:
                stats["assets"] += 1
    # 本波新入队的待确认条目在本函数末尾统一封顶（回放发生在追加之前）
    pending = canon.get("pending_updates")
    if isinstance(pending, list) and len(pending) > PENDING_UPDATES_LIMIT:
        canon["pending_updates"] = pending[-PENDING_UPDATES_LIMIT:]
    return stats


def _apply_relation(person: dict, target: str, rtype: str, chapter_id: str) -> None:
    """把一条关系更新写入人物条目（新建或变更类型并记 history）。"""
    relations = person.setdefault("relations", {})
    rel = relations.get(target)
    if rel is None:
        relations[target] = {
            "type": rtype, "chapter": str(chapter_id),
            "history": [{"chapter": str(chapter_id), "type": rtype}]}
    elif rel.get("type") != rtype:
        rel["type"] = rtype
        rel["chapter"] = str(chapter_id)
        rel.setdefault("history", []).append(
            {"chapter": str(chapter_id), "type": rtype})
        del rel["history"][:-5]


#: 待确认队列保留上限（R3 P1-01）：超出后丢弃最旧条目。
PENDING_UPDATES_LIMIT = 50


def _replay_pending(canon: dict) -> int:
    """回放待确认队列中已可命中的条目，返回回放条数（R3 P1-01）。

    R2-03 把未命中更新转入 pending_updates 以免静默丢弃，但此前无
    任何消费方：人物后来登记了，排队的更新也不回放、永久丢失，
    队列还无界膨胀。现在在 load 与每次 apply（新人物登记后）时
    回放：命中已登记人物（姓名∪别名）的条目立即应用并出队；
    其余条目按 (kind, name, target) 去重后封顶保留待人工处理。
    """
    pending = canon.get("pending_updates")
    if not isinstance(pending, list) or not pending:
        return 0
    index: dict = {}
    for p in canon.get("persons") or []:
        index.setdefault(p["name"], p)
        for a in p.get("aliases") or []:
            index.setdefault(a, p)
    replayed = 0
    remain: list[dict] = []
    for item in pending:
        if not isinstance(item, dict):
            continue
        person = index.get(str(item.get("name") or ""))
        if person is None:
            remain.append(item)
            continue
        if item.get("kind") == "relation":
            if item.get("target") and item.get("type"):
                _apply_relation(person, str(item["target"]),
                                str(item["type"]),
                                str(item.get("chapter") or ""))
                replayed += 1
            continue
        if item.get("identity"):
            person["identity"] = item["identity"]
        if item.get("status"):
            _set_status(person, item["status"], str(item.get("chapter") or ""))
        replayed += 1
    seen: set = set()
    deduped: list[dict] = []
    for item in reversed(remain):
        key = (item.get("kind") or "person", item.get("name"),
               item.get("target"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    deduped.reverse()
    canon["pending_updates"] = deduped[-PENDING_UPDATES_LIMIT:]
    if replayed:
        logger.info(f"[canon] 待确认队列回放 {replayed} 条已登记人物的更新")
    return replayed


#: 新伏笔去重阈值（R3 P1-06 收紧）：bigram 交集/较短集在模板化句式
#: （同主语同地点同动词、仅关键名词不同）下天然高分，0.6 会系统性误杀
#: 「同场景不同信物」型独立伏笔（实测 sim=0.727 被吞）。收紧到 0.8：
#: 该误杀对被放行，而 R2 的同义对（仅差虚词「的」，sim=0.8）仍拦截。
_DEDUP_SIMILARITY = 0.8


def _is_duplicate_foreshadow(new_desc: str, existing_desc: str) -> bool:
    return _desc_similarity(new_desc, existing_desc) >= _DEDUP_SIMILARITY


def _desc_similarity(a: str, b: str) -> float:
    """两段描述的字符 bigram 重叠系数（交集 / 较短集），同义改写粗判用。"""
    def _grams(s: str) -> set:
        s = re.sub(r"[\s，。、；：！？·…—「」『』（）()\"'']", "", str(s or ""))
        return {s[i:i + 2] for i in range(len(s) - 1)} or set(s)
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def _advance_foreshadow(canon: dict, item: dict, chapter_id: str) -> bool:
    """按一条回收申报推进伏笔状态机；成功推进返回 True（R2-02）。

    优先按 id 精确推进；无 id 时描述子串匹配降为兜底，且多命中时
    不自动推进（记 warning 待人工确认，避免短描述抢占错条，C2-6）。
    partial=True 时置部分回收：记 resolved_chapters，可多次推进，
    最后一次非 partial 申报才置 resolved（回收章不再停在第一次）。
    """
    target = None
    fid = str(item.get("id") or "").strip()
    if fid:
        target = next((f for f in canon["foreshadows"]
                       if f.get("id") == fid and f.get("status") != "resolved"), None)
        if target is None:
            logger.warning(f"[canon] 回收申报的伏笔编号不存在或已回收: {fid}")
            return False
    else:
        desc = str(item.get("description") or "")
        if not desc:
            return False
        hits = [f for f in canon["foreshadows"]
                if f.get("status") != "resolved"
                and (desc in f["description"] or f["description"] in desc)]
        if len(hits) > 1:
            logger.warning(
                f"[canon] 回收描述命中 {len(hits)} 条伏笔，未自动推进待人工确认: {desc[:40]}")
            return False
        if not hits:
            return False
        target = hits[0]
    chapters = target.setdefault("resolved_chapters", [])
    if str(chapter_id) not in chapters:
        chapters.append(str(chapter_id))
    target["resolved_chapter"] = str(chapter_id)
    if item.get("partial"):
        target["status"] = "partial"
    else:
        target["status"] = "resolved"
    return True


async def extract_canon_updates(req: object, chapter_texts: dict, canon: dict, *,
                                run_id: str | None = None,
                                emit: object = None) -> tuple[dict | None, dict | None]:
    """调用 LLM 抽取本批章节的档案变化，返回 (extract, usage)；不抛。

    抽取失败时 extract 为 None。usage 必须回传供调用方记账——原先
    被直接丢弃，canon 抽取（默认开启、每波一次）整段缺账（R2-04）。
    chapter_texts 为 {chapter_id: text}；正文按总预算截断后进提示词。
    调用方式与 chapter_ai.llm_detect_starts 同款（pick_endpoint +
    make_httpx_client + call_with_retry），端点取 refactor 阶段。
    """
    from core.api_client import pick_endpoint, make_httpx_client, call_with_retry
    if not chapter_texts:
        return None, None
    per = max(500, EXTRACT_TEXT_BUDGET_CHARS // max(1, len(chapter_texts)))
    body_parts = []
    for cid, text in chapter_texts.items():
        body_parts.append(f"--- 第{cid}章 ---\n{(text or '')[:per]}")
    # R2-11：档案段封顶（原先全量拼接随规模线性膨胀）——人物按最近
    # 出场优先、伏笔按埋设最早优先截断，合计不超过 EXTRACT_ARCHIVE_BUDGET_CHARS。
    all_persons = sorted(canon.get("persons") or [],
                         key=lambda p: (_is_exited(p), *_person_recency(p)))
    p_names: list[str] = []
    p_len = 0
    for p in all_persons:
        # R3 P1-14：档案段带上别名——人物仅以别名出场时 LLM 才知道
        # 其已登记，减少误报 new_persons 与同名异人消歧失败。
        aliases = p.get("aliases") or []
        label = p["name"] + (f"（别名：{'、'.join(aliases)}）" if aliases else "")
        if p_len + len(label) + 1 > EXTRACT_ARCHIVE_BUDGET_CHARS // 3 and p_names:
            break
        p_names.append(label)
        p_len += len(label) + 1
    persons = "、".join(p_names) or "（无）"
    open_sorted = sorted(
        (f for f in canon.get("foreshadows") or [] if f.get("status") != "resolved"),
        key=lambda f: _chapter_num(f.get("planted_chapter")) or 1 << 30)
    open_f: list[str] = []
    f_len = 0
    f_cap = EXTRACT_ARCHIVE_BUDGET_CHARS - p_len
    for f in open_sorted:
        line = f"{f.get('id') or '?'}：{f['description']}"
        if f_len + len(line) + 1 > f_cap and open_f:
            break
        open_f.append(line)
        f_len += len(line) + 1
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
            text, usage, _attempt = await call_with_retry(
                client, ep["api_url"], payload, emit, run_id)
    except Exception as e:
        logger.warning(f"[canon] LLM 抽取调用失败（忽略）: {str(e)[:160]}")
        return None, None
    extract = parse_canon_extract(text)
    if extract is None:
        logger.warning(f"[canon] LLM 抽取输出无法解析（忽略）: {str(text)[:160]}")
    return extract, usage


def _person_line(p: dict) -> str:
    aliases = "、".join(p.get("aliases") or [])
    alias_part = f"（别名：{aliases}）" if aliases else ""
    identity = p.get("identity") or "身份待补"
    status = p.get("status") or "状态未明"
    if p.get("appearances"):
        chapters = (f"首章={p.get('first_chapter') or '—'}，"
                    f"最近章={p.get('last_chapter') or '—'}，共{p['appearances']}次")
    else:
        chapters = "、".join(str(c) for c in p.get("chapters") or []) or "—"
    rel_part = ""
    relations = p.get("relations") or {}
    if relations:
        # R3 P1-09：按最近变化章降序取前 4——旧实现按 dict 插入序，
        # 最新建立/变化的关系反而被最早的陈旧关系挤出注入。
        recent = sorted(
            relations.items(),
            key=lambda kv: -(_chapter_num(kv[1].get("chapter")) or -1))
        rel_part = "；关系=" + "、".join(
            f"{t}:{r.get('type')}" for t, r in recent[:4])
    return (f"- **{p['name']}**{alias_part}：身份={identity}；状态={status}；"
            f"出场={chapters}{rel_part}")


def _asset_line(a: dict) -> str:
    holder = a.get("holder") or "—"
    status = a.get("status") or "—"
    return f"- **{a['name']}**：持有/所在={holder}；状态={status}；最近章={a.get('chapter') or '—'}"


def _chapter_num(raw: object) -> int | None:
    m = re.match(r"\s*(\d+)", str(raw or ""))
    return int(m.group(1)) if m else None


def _foreshadow_line(f: dict, current_chapter: int | None = None) -> str:
    state = {"resolved": "已回收", "partial": "部分回收"}.get(
        f.get("status") or "", "未回收")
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
        for p in canon["persons"]:
            lines.append(_person_line(p))
            # R3 P1-10：status_history 此前只写不读（不注入、不渲染），
            # 用户无从「待查」。在人读版里以子行呈现最近 2 条旧状态；
            # 不进注入上下文以免占预算。历史末条即当前状态，不重复。
            history = p.get("status_history") or []
            for h in history[:-1][-2:]:
                lines.append(
                    f"  - 历史状态（章={h.get('chapter') or '—'}）：{h.get('status')}")
    else:
        lines.append("- （暂无人物记录）")
    lines.append("")
    lines.append("## 伏笔表")
    if canon["foreshadows"]:
        lines.extend(_foreshadow_line(f) for f in canon["foreshadows"])
    else:
        lines.append("- （暂无伏笔记录）")
    lines.append("")
    lines.append("## 地点 / 物品台账")
    if canon.get("assets"):
        lines.extend(_asset_line(a) for a in canon["assets"])
    else:
        lines.append("- （暂无台账记录）")
    # R3 P1-01：待确认队列对用户可见（此前只存在于 JSON、无人能查）
    pending = canon.get("pending_updates") or []
    if pending:
        lines.append("")
        lines.append("## 待确认更新（未命中已登记人物，登记后自动回放）")
        for item in pending:
            if item.get("kind") == "relation":
                lines.append(
                    f"- [关系] {item.get('name')} → {item.get('target')}："
                    f"{item.get('type')}（章={item.get('chapter') or '—'}）")
            else:
                lines.append(
                    f"- [人物] {item.get('name')}："
                    f"身份={item.get('identity') or '—'}；"
                    f"状态={item.get('status') or '—'}"
                    f"（章={item.get('chapter') or '—'}）")
    return "\n".join(lines) + "\n"


#: status 含这些词的人物视为已退场：注入时降权到常驻人物末尾（R2-01）。
_EXITED_MARKERS = ("死亡", "已死", "去世", "牺牲", "身亡", "殒命", "退场", "圆寂")

#: 注入预算的伏笔预留比例：人物块不得先行吃满共享预算（R2-01）。
_FORESHADOW_RESERVE_RATIO = 0.45
#: 关键词命中的已回收伏笔最多注入条数（默认已回收不注入，R2-01）。
_RESOLVED_HIT_LIMIT = 3


def _is_exited(person: dict) -> bool:
    """退场判定（R3 P1-11 收紧）：按标点分段，标记须出现在段首
    （可带「已/已经」前缀）。旧实现是全文子串匹配，「获得死亡之瞳」
    这类能力/道具名会被误判退场、主角被系统性降权。"""
    status = str(person.get("status") or "")
    for seg in re.split(r"[；;，,、。！？\s]+", status):
        seg = seg.strip()
        if not seg:
            continue
        core = seg
        for prefix in ("已经", "已"):
            if core.startswith(prefix):
                core = core[len(prefix):]
                break
        if any(seg.startswith(m) or core.startswith(m)
               for m in _EXITED_MARKERS):
            return True
    return False


def _person_recency(person: dict) -> tuple:
    """常驻人物排序键：最近出场越近越靠前，其次出场次数多者靠前。"""
    last = _chapter_num(person.get("last_chapter"))
    if last is None:
        nums = [n for n in (_chapter_num(c) for c in person.get("chapters") or [])
                if n is not None]
        last = max(nums) if nums else -1
    count = int(person.get("appearances") or len(person.get("chapters") or []))
    return (-last, -count)


def build_canon_context(canon: dict, *, keywords: tuple[str, ...] = (),
                        budget_chars: int = CANON_BUDGET_CHARS,
                        current_chapter: int | None = None) -> str:
    """按预算注入结构化台账摘要（R2-01 重写）。

    - 预算分块预留：伏笔块先锁定 ``_FORESHADOW_RESERVE_RATIO`` 份额，
      人物块不得先行吃满；两块各自未用完的额度在第二轮互相借用。
    - 人物：关键词命中优先；常驻按「最近出场近→远、出场次数多→少」
      排序；已死亡/退场人物降权到常驻末尾（命中时仍优先）。
    - 伏笔：未回收优先（命中在前，其余按埋设最早在前）；已回收默认
      不注入，仅关键词命中时保留最近 ``_RESOLVED_HIT_LIMIT`` 条。
    - 预算按行长 + 1（换行符）核算，注入总长不超过 budget_chars。

    返回空字符串表示本轮无档案可注入（空档案 / 预算内无条目）。
    """
    persons = canon.get("persons") or []
    foreshadows = canon.get("foreshadows") or []
    keywords = tuple(k for k in keywords if str(k).strip())

    def _hit(*candidates: str) -> bool:
        return any(k and c and k in c for c in candidates for k in keywords)

    p_hit = [p for p in persons if _hit(p["name"], *p.get("aliases", []))]
    p_rest = [p for p in persons if p not in p_hit]
    p_rest.sort(key=lambda p: (_is_exited(p), *_person_recency(p)))

    def _f_order(f: dict) -> tuple:
        planted = _chapter_num(f.get("planted_chapter"))
        return (planted if planted is not None else 1 << 30,)

    f_open = [f for f in foreshadows if f.get("status") != "resolved"]
    f_open_hit = [f for f in f_open if _hit(f["description"])]
    f_open_rest = sorted((f for f in f_open if f not in f_open_hit), key=_f_order)
    f_resolved_hit = [f for f in foreshadows
                       if f.get("status") == "resolved" and _hit(f["description"])]
    f_resolved_hit.sort(
        key=lambda f: -(_chapter_num(f.get("resolved_chapter")) or -1))
    f_ordered = f_open_hit + f_open_rest + f_resolved_hit[:_RESOLVED_HIT_LIMIT]

    p_lines = [_person_line(p) for p in p_hit + p_rest]
    f_lines = [_foreshadow_line(f, current_chapter) for f in f_ordered]
    p_header = "【人物档案（仅用于保持称谓与状态一致，不要复述进正文）】"
    f_header = "【伏笔档案（保持埋设与回收的连续性，不要剧透回收安排）】"

    def _cost(line: str) -> int:
        return len(line) + 1  # 换行符一并计入预算（R2 低项 C2-4）

    def _select(lines: list[str], header: str, cap: int) -> tuple[list[str], int]:
        """在 cap 内贪心选行（表头计入 cap）；返回 (选中行, 实际占用)。

        一行都没选进时占用记 0——表头不会被输出，不应占额度。
        """
        if not lines or _cost(header) > cap:
            return [], 0
        picked: list[str] = []
        used = _cost(header)
        for line in lines:
            if used + _cost(line) <= cap:
                picked.append(line)
                used += _cost(line)
        return picked, used if picked else 0

    # 第一轮：各块只用自己的份额——伏笔预留 _FORESHADOW_RESERVE_RATIO，
    # 人物用剩余份额；无伏笔时人物可用全额（反之亦然）。
    f_reserve = int(budget_chars * _FORESHADOW_RESERVE_RATIO) if f_lines else 0
    p_cap = budget_chars - f_reserve if f_lines else budget_chars
    p_sel, p_used = _select(p_lines, p_header, p_cap)
    f_sel, f_used = _select(f_lines, f_header, budget_chars - p_used)
    # 第二轮互借：伏笔先用总额度补选（历史上被饿死的一方），人物后补。
    # R3 P1-03：旧实现以「本块首轮非空」为借用前提，首轮全灭的块（单行
    # 超过本块 cap）永远借不到对方闲置额度，整块被饿死。现改为只要
    # 还有未选行就可借；首轮为空的块借第一行时须补计本块表头成本。
    total = p_used + f_used

    def _borrow(sel: list[str], lines: list[str], header: str) -> None:
        nonlocal total
        for line in (ln for ln in lines if ln not in sel):
            head = 0 if sel else _cost(header)
            if total + head + _cost(line) <= budget_chars:
                total += head + _cost(line)
                sel.append(line)

    _borrow(f_sel, f_lines, f_header)
    _borrow(p_sel, p_lines, p_header)
    # 借用补选的行追加到本块末尾，顺序仍保持块内优先级（补选集是原序子集）。

    block: list[str] = []
    if p_sel:
        block.append(p_header)
        block.extend(p_sel)
    if f_sel:
        block.append(f_header)
        block.extend(f_sel)
    # 地点/物品台账用剩余预算注入（不占人物/伏笔预留）
    assets = canon.get("assets") or []
    if assets and total < budget_chars:
        a_header = "【地点物品台账（保持持有关系与状态一致）】"
        # R3 P1-09：资产按最近变更章降序，截断时优先保留最近的
        assets = sorted(assets,
                        key=lambda a: -(_chapter_num(a.get("chapter")) or -1))
        a_sel, a_used = _select([_asset_line(a) for a in assets], a_header,
                                budget_chars - total)
        if a_sel:
            block.append(a_header)
            block.extend(a_sel)
    return "\n".join(block)
