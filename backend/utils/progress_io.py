"""progress.json 的统一读取。

为什么需要集中读：
原实现散落各处 `json.loads(p.read_text(encoding='utf-8'))`，有两个共同缺陷：

1. **不认 BOM**：用 `utf-8` 读带 BOM 的文件会抛 JSONDecodeError。BOM 可能来自
   用户手工编辑、OneDrive 等同步工具、或外部工具改写。
2. **静默降级**：`_load_or_init_progress` 原本 `except Exception: pass` 后直接
   `init_progress()` —— 于是**任何**一次读失败（文件被占用、杀毒软件扫描、
   崩溃残留的半截文件、磁盘抖动）都会让程序当成"没有进度"，**新建一份并覆盖**，
   用户的断点续跑状态就此消失。这正是"跑了一半重开却像没保存"的成因之一。

约定：
- `try_read_progress`：文件不存在返回 None；**存在但读不了就抛**，
  绝不把"读失败"伪装成"没有进度"。
- 读取一律用 `utf-8-sig`（兼容有无 BOM）。
"""

import copy
import json
import logging
import threading
from collections import OrderedDict
from pathlib import Path

from utils.atomic import atomic_write_json

logger = logging.getLogger(__name__)


class ProgressUnreadable(RuntimeError):
    """progress.json 存在但无法解析/读取。"""


# 审计 M3：DB 同步失败不能只吞进日志——记录到进程内注册表，状态接口
# 据此向用户提示「双写分叉」；下一次同步成功即清除。
_DB_SYNC_FAILURES: dict[str, str] = {}


def _db_sync_key(progress_path: Path) -> str:
    """注册表键统一规范化（R3 P3-05）：resolve 后的规范路径，
    避免写入方与 status 查询方路径表示法不同（相对/链接别名）
    时查不到、M3 分叉告警静默失效。"""
    import os

    try:
        return os.path.normcase(str(Path(progress_path).resolve()))
    except OSError:
        return str(progress_path)


def get_db_sync_failure(progress_path: Path) -> str | None:
    """返回该 progress.json 最近一次 .tfproj.db 同步失败信息（无则 None）。"""
    return _DB_SYNC_FAILURES.get(_db_sync_key(progress_path))


def _sync_project_db_safely(progress_path: Path, data: dict) -> None:
    """将 `progress.json` 镜像同步到同目录 `.tfproj.db`（非 `progress.json` 文件跳过）。"""
    p = Path(progress_path)
    if p.name != "progress.json":
        return
    try:
        from core.project_db import get_project_db
        get_project_db(p.parent).sync_from_progress(data, progress_path=p)
        _DB_SYNC_FAILURES.pop(_db_sync_key(p), None)
    except Exception as e:
        _DB_SYNC_FAILURES[_db_sync_key(p)] = f"{type(e).__name__}: {e}"
        logger.warning(f"[progress_io] .tfproj.db 同步失败（progress.json 已完好）: {e}")


def read_progress(path: Path) -> dict:
    """读取 progress.json；失败抛 ProgressUnreadable（绝不返回空 dict 糊弄）。"""
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise ProgressUnreadable(f"progress.json 无法读取：{e}") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ProgressUnreadable(
            f"progress.json 格式损坏（第 {e.lineno} 行第 {e.colno} 列）：{e.msg}。"
            f"为避免覆盖你的进度，程序不会自动重建；请修复该文件或改用新的输出目录。") from e
    if not isinstance(data, dict):
        raise ProgressUnreadable("progress.json 顶层结构不是对象，无法解析为进度")
    if p.name == "progress.json" and not (p.parent / ".tfproj.db").is_file():
        _sync_project_db_safely(p, data)
    return data


def try_read_progress(path: Path):
    """文件不存在 → None；存在但读不了 → 抛 ProgressUnreadable。"""
    p = Path(path)
    if not p.exists():
        return None
    return read_progress(p)


def is_completed(progress: dict) -> bool:
    """判断一次 run 是否真正走完了 phase4。

    不能再用 `bool(finished_at)`：finally 在失败/停止时也会写这个时间戳，
    否则历史会把中断任务显示成「已完成」。`completed` 只允许在
    phase4_finalize 成功返回后置 true。

    旧版本 progress 没有该字段：回退到「phase4 + finished_at」以保持兼容。
    旧数据里 phase4 中途失败的情况无法区分，但新 run 一律以显式字段为准。
    """
    if not isinstance(progress, dict):
        return False
    if "completed" in progress:
        return bool(progress.get("completed"))
    return bool(progress.get("finished_at")) and progress.get("current_phase") == "phase4"


# ---------------------------------------------------------------------------
# #4 阻塞 I/O 线程化配套同步原语
#
# 事件循环里原本直接 read_text / json.loads / rmtree / unlink / restore：
# progress.json 可达数十 MB，一次 json.loads 就能在事件循环里阻塞数十毫秒，
# SSE 心跳抖动、pause/stop 端点排队。这里提供纯同步读写函数，路由层用
# asyncio.to_thread 调用，把磁盘与解析开销移出事件循环线程。
# ---------------------------------------------------------------------------

def load_progress_dict(path: Path) -> dict:
    """同步读取 progress.json 的薄封装（供 asyncio.to_thread 调用）。"""
    return read_progress(path)


def save_progress_dict(path: Path, data: dict) -> None:
    """progress.json 的唯一写入口：紧凑排版 + 仍然 fsync（B2.3），并同步 `.tfproj.db`。

    这份文件是机器状态（缝合锚点内嵌全文时可达数十 MB），indent=2 让字节数与写盘量
    翻倍以上，而没有任何人类依赖它的可读性（文档把它当状态、测试一律 json.loads）。
    fsync 保留：掉电语义不能因为「想写小一点」被悄悄换掉。

    写后剔除该路径的缓存条目：write 由 progress_lock 串行化，但读侧缓存若按旧
    mtime/size 命中，会在同一秒快速连写时返回上一版内容。

    R2-10：落盘前断言 current_phase 合法——写进一个 PHASE_ORDER 不
    认识的阶段名等于把续跑决策埋雷，宁可在此响亮失败。
    """
    phase = data.get("current_phase") if isinstance(data, dict) else None
    if phase and phase not in KNOWN_PHASES:
        raise ValueError(
            f"拒绝落盘未知阶段名 current_phase={phase!r}（合法值见 KNOWN_PHASES）")
    p = Path(path)
    atomic_write_json(p, data, pretty=False, sync=True)
    with _CACHE_LOCK:
        _progress_cache.pop(p, None)
    _sync_project_db_safely(p, data)


def merge_progress_write(path: Path, mutate) -> dict:
    """重读磁盘 → 把磁盘副本交给 mutate 就地改 → 写回，返回改后的副本。

    存在的理由（R4/R12 的真实错法）：调用方手上的 progress 常常是**一次 LLM 调用之前**
    读的快照，几十秒后拿它整份盖盘，会把期间别的写者（心跳、验收端点、另一章的重写、
    log_error）写进去的键一并抹掉。这里把「读-改-写」收拢成一次，改的对象是刚读到的
    内容，所以只有本次真正动过的键会被并入。

    mutate 必须是纯磁盘语义（不要闭包旧快照的键值），且**不得包含网络/LLM 调用**：
    调用方已持有 progress_lock，这段在锁里跑。
    """
    disk = read_progress(path)
    mutate(disk)
    save_progress_dict(path, disk)
    return disk


def absorb_concurrent_review_fields(mem_progress: dict, progress_path: Path) -> None:
    """将「边跑边审」或单章重写并发写到磁盘的审阅态/质检覆盖并回流水线内存 progress。

    调用方须已持有 `state.progress_lock`；磁盘文件尚不存在或损坏时静默跳过，不阻断主路径。
    """
    p = Path(progress_path)
    if not p.is_file() or not isinstance(mem_progress, dict):
        return
    try:
        disk = read_progress(p)
    except Exception:
        return

    disk_reviews = disk.get("chapter_reviews")
    if isinstance(disk_reviews, dict) and disk_reviews:
        mem_reviews = mem_progress.setdefault("chapter_reviews", {})
        if isinstance(mem_reviews, dict):
            for cid, val in disk_reviews.items():
                mem_reviews[cid] = copy.deepcopy(val)

    disk_rc = disk.get("regen_count")
    if isinstance(disk_rc, dict) and disk_rc:
        mem_rc = mem_progress.setdefault("regen_count", {})
        if isinstance(mem_rc, dict):
            for cid, cnt in disk_rc.items():
                try:
                    mem_rc[cid] = max(int(mem_rc.get(cid, 0) or 0), int(cnt or 0))
                except (TypeError, ValueError):
                    pass

    disk_overrides = disk.get("chapter_qc_overrides")
    if isinstance(disk_overrides, dict) and disk_overrides:
        mem_overrides = mem_progress.setdefault("chapter_qc_overrides", {})
        if isinstance(mem_overrides, dict):
            for cid, issues in disk_overrides.items():
                if isinstance(issues, list):
                    mem_overrides[str(cid)] = copy.deepcopy(issues)

        qc = mem_progress.get("batch_qc")
        if isinstance(qc, dict):
            for b in mem_progress.get("batches") or []:
                if not isinstance(b, dict):
                    continue
                bid = str(b.get("batch_id"))
                if bid not in qc:
                    continue
                b_cids = {str(x) for x in (b.get("chapter_ids") or [])}
                touched = b_cids & set(str(k) for k in disk_overrides.keys())
                if not touched:
                    continue
                kept = [
                    i for i in (qc.get(bid) or [])
                    if isinstance(i, dict) and str(i.get("chapter_id")) not in touched
                ]
                added: list[dict] = []
                for t_cid in sorted(touched):
                    ov = disk_overrides.get(t_cid)
                    if isinstance(ov, list):
                        added.extend(x for x in ov if isinstance(x, dict))
                qc[bid] = (kept + added)[:50]
            mem_progress["pre_stitch_issues"] = [
                i for issues in qc.values() for i in (issues or [])
                if isinstance(i, dict) and i.get("severity") == "bad"
            ][:200]


_CACHE_LOCK = threading.Lock()
# 缓存值 = ((mtime_ns, size), 解析后的 dict)；按 mtime_ns + size 双条件失效。
# 命中返回 deepcopy：经缓存的读方（routes/status.py）虽只读，但 deepcopy 让调用方
# 自由改写也不会污染缓存本体，成本约 1ms。
_progress_cache: OrderedDict[Path, tuple[tuple[int, int], dict]] = OrderedDict()
# 缓存总字节软上限：用 stat().st_size（免费）记账，超阈值按 LRU 淘汰最旧条目，
# 而不是「单文件 >4MB 就永不缓存」——后者让最大的书每次轮询都全价解析。
_CACHE_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_cache_bytes = 0


def read_progress_cached(path: Path) -> dict:
    """线程安全的 progress.json 缓存读取。

    缓存键 = 路径；失效依据 mtime + size。LRU 按总字节（stat.st_size）淘汰，
    不做二次 json.dumps 估算大小（那会在 11MB 文件上多花 34ms）。
    """
    path = Path(path)
    st = path.stat()
    stamp = (st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        cached = _progress_cache.get(path)
        if cached and cached[0] == stamp:
            _progress_cache.move_to_end(path)
            return copy.deepcopy(cached[1])
    data = read_progress(path)
    global _cache_bytes
    with _CACHE_LOCK:
        old = _progress_cache.get(path)
        if old:
            _cache_bytes -= old[0][1]
        _progress_cache[path] = (stamp, data)
        _progress_cache.move_to_end(path)
        _cache_bytes += st.st_size
        while _cache_bytes > _CACHE_MAX_TOTAL_BYTES and len(_progress_cache) > 1:
            _k, _v = _progress_cache.popitem(last=False)
            _cache_bytes -= _v[0][1]
    return copy.deepcopy(data)


def clear_progress_cache() -> None:
    """测试辅助：清空状态缓存并释放 `.tfproj.db` 连接池。"""
    global _cache_bytes
    with _CACHE_LOCK:
        _progress_cache.clear()
        _cache_bytes = 0
    try:
        from core.project_db import close_all_project_dbs
        close_all_project_dbs()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# #17 progress.json 版本迁移
#
# 旧版本 progress 缺字段时，下游代码有的直接索引（KeyError）、有的 setdefault 兜底。
# 这里在续跑入口统一回填默认值并升级 schema 版本；纯函数、幂等、不覆盖已有值。
# 注意：`schema_version` 字段历史上存的是应用版本号字符串，与这里独立的整数
# progress_schema_version 不是一回事，互不替代。
# ---------------------------------------------------------------------------

PROGRESS_SCHEMA_VERSION = 2

# 缺省字段回灌表：key → 默认值。旧文件缺这些键时补回，保证下游直接索引不抛错。
_PROGRESS_DEFAULTS: dict[str, object] = {
    "chapters": [], "batches": [], "batch_qc": {}, "pre_stitch_issues": [],
    "error_logs": [], "regen_count": {}, "accepted_batches": [], "completed_files": [],
    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "estimated": False},
    "batch_usage": {}, "stage_usage": {}, "polish_log": [],
    "models": {}, "config_drift": [], "auto_rewritten_batches": [],
    "auto_rewrite_count": 0, "auto_rewrite_log": [], "stitch_failures": [],
    "virtual_chapter_map": [], "cross_batch_virtual": [], "stitch_anchors": [],
    "stitch_virtual_done": [], "stitch_batch_done": [], "processed_batches": [],
    "current_processing_batch": 0, "fix_list": [], "blueprint_confirmed": False,
    "blueprint_user_edited": False, "completed": False, "refactor_mode": "full_rewrite",
    "refactor_gates": {}, "forbidden_canon": [], "name_map": {},
}


# R2-10：合法阶段名集合（与 routes/state.py 的 PHASE_ORDER 保持同步；
# utils 不能反向 import routes，故在此镜像一份，改一处必须改两处）。
KNOWN_PHASES = frozenset({
    "phase0", "phase0_confirm", "phase1", "phase1_fixreview",
    "phase2", "phase2_waiting", "phase3_accept", "phase3_qc",
    "phase3-1", "phase4",
})

# 历史阶段名 → 现行名。旧版把重构阶段记作 "phase3"，现行 PHASE_ORDER
# 里只有 "phase3-1"；不归一的话 phase_index 返回 -1，phase_passed()
# 全错、续跑决策失效（R2-10）。
_LEGACY_PHASE_MAP = {
    "phase3": "phase3-1",
    "phase3_1": "phase3-1",
    "phase3.1": "phase3-1",
    "phase0-confirm": "phase0_confirm",
    "phase1-fixreview": "phase1_fixreview",
    "phase2-waiting": "phase2_waiting",
    "phase3-accept": "phase3_accept",
    "phase3-qc": "phase3_qc",
}


def migrate_progress(data: dict) -> tuple[dict, list[str]]:
    """对内存中的 progress dict 做版本回填；返回 (迁移后 dict, 已应用迁移名列表)。

    已是当前 schema 版本时原样返回、空列表；旧文件缺字段按 `_PROGRESS_DEFAULTS`
    补回，**不覆盖已有值**。

    注意：默认值里含可变对象（list/dict），必须 deepcopy 后再挂进 data ——
    直接引用模块级 `_PROGRESS_DEFAULTS` 会让多本书共享同一对象，A 书 append
    chapters / 改 usage 会污染 B 书（人工确认闸门 accepted_batches 也会因此
    被跨书静默跳过）。
    """
    if not isinstance(data, dict):
        raise ProgressUnreadable("progress 顶层不是对象，无法迁移")
    applied: list[str] = []
    if data.get("progress_schema_version") != PROGRESS_SCHEMA_VERSION:
        applied.append(f"backfill_defaults_v{PROGRESS_SCHEMA_VERSION}")
        for key, default in _PROGRESS_DEFAULTS.items():
            if key not in data or data[key] is None:
                data[key] = copy.deepcopy(default)
        data["progress_schema_version"] = PROGRESS_SCHEMA_VERSION
    # R2-10：阶段名归一与 schema 版本无关，每个旧文件都要过
    phase = data.get("current_phase")
    if isinstance(phase, str) and phase in _LEGACY_PHASE_MAP:
        data["current_phase"] = _LEGACY_PHASE_MAP[phase]
        applied.append(f"normalize_phase:{phase}->{data['current_phase']}")
    # 历史明文一次性清洗：修复前写出的 progress.json 里 models[*].api_key 等
    # 字段是明文落盘的，迁移时就地脱敏，避免跨进程重启后仍从磁盘读回明文。
    scrub_models(data)
    return data, applied


def scrub_models(data: dict) -> None:
    """就地清洗 data['models'] 里的敏感键（历史明文一次性修复）。

    models 形如 {"phase1": {"api_key": "sk-..."}, ...}；递归遍历，把命中的
    敏感键值替换为 '***'。无 models 字段时 no-op。
    """
    models = data.get("models")
    if not isinstance(models, dict):
        return
    from utils.redact import redact  # 延迟导入，避免循环依赖
    data["models"] = redact(models)


def migrate_progress_file(progress_path: Path, *, backup: bool = True
                          ) -> tuple[dict, list[str]]:
    """读盘 → 迁移 → 需要时原子写回并留 `.bak`；返回 (迁移后 dict, 迁移名列表)。

    备份只在确实发生迁移时写；备份失败不阻断迁移（原文件内容已在内存 data 中）。
    """
    path = Path(progress_path)
    raw = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ProgressUnreadable(f"progress.json 格式损坏，无法迁移：{e.msg}") from e
    if not isinstance(data, dict):
        raise ProgressUnreadable("progress.json 顶层结构不是对象，无法迁移")
    data, applied = migrate_progress(data)
    if applied:
        if backup:
            bak = Path(progress_path).with_suffix(Path(progress_path).suffix + ".bak")
            try:
                bak.write_text(raw, encoding="utf-8")
            except OSError:
                logger.warning(f"[progress] 迁移备份写入失败（忽略）: {bak}")
        atomic_write_json(Path(progress_path), data)
    return data, applied