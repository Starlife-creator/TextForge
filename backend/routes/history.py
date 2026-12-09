"""任务历史：跨会话记录「跑过哪些书、跑到哪、为什么停的」。

动机：progress.json 住在各个输出目录里，而用户往往只记得「我跑过一本书」，
不记得当时选了哪个输出目录 —— 于是看到「没保存」就以为白跑了。这里用一份
集中注册表把「输出路径 → 上次状态」串起来，并让界面能一键续跑/打开/清空。

存储：数据目录/runs.json（小型元数据，不含进度正文）。便携包下数据目录即
exe 旁的 data/ 子目录，随包移动；安装版回退 %APPDATA%/TextForge/runs.json。
**刻意不扫盘、不读 progress.json 来列历史**：progress.json 在缝合阶段可能达数十 MB
（锚点内嵌全文），每次列历史都去读一遍会直接卡住界面。元数据由流水线在关键节点
（心跳/起止/错误）主动 upsert 进来。
"""

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Query

from routes import state
from utils.appdir import ensure_data_dir
from utils.errors import raise_internal_error
from utils.atomic import atomic_write_json
from utils.progress_io import is_completed
from utils.redact import redact

logger = logging.getLogger("textforge")
router = APIRouter()

MAX_ENTRIES = 50
_TRIM_CHARS = 200
# 进程内串行化 runs.json 的读-改-写：record_progress（流水线线程）与
# history_forget/clear（用户点按钮）可能并发，无锁时后写者整份覆盖前写者。
_REGISTRY_LOCK = threading.RLock()


def _registry_path() -> Path:
    return ensure_data_dir() / "runs.json"


def _load() -> dict:
    p = _registry_path()
    if not p.exists():
        return {"entries": {}}
    # R3 P3-07：区分失败类型——OSError（杀软占用/与 atomic replace
    # 撞车的瞬时 PermissionError 等）绝不返回空表：写者（upsert 在锁内
    # _load 后整份写回）拿到空表会把全部历史一次清空，这正是
    # progress 侧已根治的故障模式。上抛让调用方响亮失败；
    # 只有内容损坏（JSON 解码/编码错误）才走「备份 + 重置」。
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        raise
    except UnicodeDecodeError:
        raw = None
    data = None
    parse_error: Exception | None = None
    if raw is not None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            parse_error = e
    else:
        parse_error = UnicodeDecodeError("utf-8", b"", 0, 1, "文件非 UTF-8")
    if parse_error is not None:
        try:
            import shutil
            shutil.copy2(p, p.with_suffix(".json.bak"))
        except OSError as bak_e:
            logger.debug(f"[history] runs.json 备份失败（忽略）: {bak_e}")  # 审计 L1
        logger.warning(f"[history] runs.json 无法解析，已备份为 .bak 后重置：{parse_error}")
        return {"entries": {}}
    if isinstance(data, dict) and isinstance(data.get("entries"), dict):
        # 历史一次性清洗：修复前落盘的 config_drift / last_error 里可能已有明文
        # 密钥，那些字节删不掉也没法回填，只能在读侧兜底，保证界面与响应不还原样输出。
        for entry in data["entries"].values():
            if not isinstance(entry, dict):
                continue
            for k in ("config_drift", "last_error"):
                if k in entry:
                    entry[k] = redact(entry[k])
        return data
    return {"entries": {}}


def _load_locked() -> dict:
    """持注册表锁读（R3 P3-07）：列表/导出等锁外调用方统一走这里，
    避免与持锁写者并发读到半程替换的文件。锁为 RLock，upsert
    等已持锁路径直接调 _load 不受影响。"""
    with _REGISTRY_LOCK:
        return _load()


def _norm(path: str) -> str:
    # R3 P3-05：与 ProjectDB 连接池同口径 resolve 规范化，
    # 避免同一目录经链接/别名路径在注册表里分裂成两条。
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except Exception:
        return path or ""


def upsert(output_path: str, meta: dict) -> None:
    """把某个输出目录的状态写入注册表（幂等，按路径去重，最新在前）。"""
    if not output_path:
        return
    key = _norm(output_path)
    with _REGISTRY_LOCK:
        reg = _load()
        entries = reg["entries"]
        prev = entries.get(key) or {}
        e = dict(prev)
        e["output_path"] = output_path
        for k in ("novel_name", "input_path", "input_mode", "current_phase",
                  "total_chapters", "batches_done", "batches_total", "finished",
                  "finished_at", "chapter_detection", "regen_total", "config_drift"):
            if k in meta and meta[k] is not None:
                # P0-1：历史注册表不得留存明文密钥；config_drift 落 runs.json 前兜底脱敏。
                e[k] = redact(meta[k]) if k == "config_drift" else meta[k]
        errs = meta.get("last_error")
        if errs:
            # 先脱敏、后截断：截断点可能正落在凭据中间，剩下的碎片短于模式要求的
            # 6 个 ASCII，于是既躲过脱敏、又留在 runs.json 里。
            e["last_error"] = str(redact(errs))[:_TRIM_CHARS]
        elif meta.get("clear_error"):
            e.pop("last_error", None)
        e["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        e.setdefault("created_at", e["updated_at"])
        entries[key] = e
        # 只保留最近 MAX_ENTRIES 条
        ordered = sorted(entries.items(), key=lambda kv: kv[1].get("updated_at", ""), reverse=True)
        reg["entries"] = dict(ordered[:MAX_ENTRIES])
        try:
            atomic_write_json(_registry_path(), reg)
        except Exception as ex:
            logger.warning(f"[history] 写入 runs.json 失败：{ex}")


def _meta_from_progress(progress: dict) -> dict:
    """从 progress.json 抽取注册表需要的元数据。"""
    batches = progress.get("batches") or []
    errs = progress.get("error_logs") or []
    regen_count = progress.get("regen_count") or {}
    return {
        "novel_name": progress.get("novel_name"),
        "input_path": progress.get("input_path"),
        "input_mode": progress.get("input_mode"),
        "current_phase": progress.get("current_phase"),
        "total_chapters": len(progress.get("chapters") or []),
        "batches_done": sum(1 for b in batches if b.get("status") == "phase3_done"),
        "batches_total": len(batches),
        "finished": is_completed(progress),
        "finished_at": progress.get("finished_at"),
        "chapter_detection": progress.get("chapter_detection"),
        # #3：单章重生成总次数随历史展示（与质量报告摘要同源）。
        "regen_total": sum(int(v or 0) for v in regen_count.values()),
        # P0-1：抽取元数据时即脱敏，杜绝明文密钥写入 runs.json。
        "config_drift": redact(progress.get("config_drift") or []),
        "last_error": (errs[-1].get("message") if errs else None),
    }


def record_progress(progress_path: Path, progress: dict) -> None:
    """由流水线调用：把当前 progress 的元数据同步进历史注册表。"""
    try:
        output_path = progress.get("output_path") or str(Path(progress_path).parent)
        upsert(output_path, _meta_from_progress(progress))
    except Exception as e:
        logger.warning(f"[history] record_progress 失败：{e}")


def _write_registry(reg: dict) -> None:
    """同步写注册表（供 asyncio.to_thread 调用）。"""
    atomic_write_json(_registry_path(), reg)


@router.get("/api/history")
async def history_list(limit: int = Query(30)):
    """任务历史列表（最近优先）。额外标注当前正在跑的那条。"""
    # #4：runs.json 读取移出事件循环。
    reg = await asyncio.to_thread(_load_locked)
    items = list(reg["entries"].values())
    items.sort(key=lambda e: e.get("updated_at", ""), reverse=True)
    cur = _norm(state.current_output_path or "")
    out = []
    for e in items[:max(1, min(limit, MAX_ENTRIES))]:
        e = dict(e)
        e["is_current"] = bool(cur) and _norm(e.get("output_path", "")) == cur
        e["running"] = e["is_current"] and state.pipeline_running
        e.pop("chapter_detection", None)   # 列表不需要，减小体积
        out.append(e)
    return {"items": out}


def _forget_locked(key: str) -> None:
    with _REGISTRY_LOCK:
        reg = _load()
        reg["entries"].pop(key, None)
        atomic_write_json(_registry_path(), reg)


def _clear_locked() -> None:
    with _REGISTRY_LOCK:
        atomic_write_json(_registry_path(), {"entries": {}})


@router.post("/api/history/forget")
async def history_forget(payload: dict = Body(...)):
    """把某条从历史里移除（只删注册表记录，不动磁盘文件）。"""
    output_path = (payload.get("output_path") or "").strip()
    if not output_path:
        raise HTTPException(422, "缺少 output_path")
    try:
        await asyncio.to_thread(_forget_locked, _norm(output_path))
    except Exception as e:
        # 审计 M7：500 不回传内部异常文本，统一走脱敏出口（详情入日志）
        raise raise_internal_error(e, "写入失败，详情请查看后端日志", "history_forget")
    return {"status": "forgotten"}


@router.post("/api/history/clear")
async def history_clear():
    """清空整个历史注册表（只清注册表，不动任何磁盘文件）。"""
    try:
        await asyncio.to_thread(_clear_locked)
    except Exception as e:
        raise raise_internal_error(e, "清空失败，详情请查看后端日志", "history_clear")
    return {"status": "cleared"}


def export_history() -> dict:
    """导出全量历史注册表（纯同步，供线程池调用）。条目落库时已脱敏。"""
    reg = _load_locked()
    entries = sorted(
        reg["entries"].values(),
        key=lambda e: e.get("updated_at", ""),
        reverse=True,
    )
    return {
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "count": len(entries),
        "entries": entries,
    }


@router.get("/api/history/export")
async def history_export():
    """#17：把历史注册表导出为 JSON 附件下载（备份/迁移用，不含 progress 正文）。"""
    from fastapi.responses import JSONResponse
    data = await asyncio.to_thread(export_history)
    filename = f"textforge-history-{time.strftime('%Y%m%d-%H%M%S')}.json"
    return JSONResponse(
        content=data,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )